/* Guided probing wizard: step through refresh, VRR floor, or FRL/DSC candidates one reversible trial at a time. */
(() => {
    "use strict";

    const VRR_FLOORS = [48, 44, 40, 36, 30];
    const REFRESH_OFFSETS = [0, 10, 20, 24, 45];
    const FRL_LADDER = [
        {frl: 6, gbps: 48, dsc: false, label: "FRL 6 (48G)"},
        {frl: 5, gbps: 40, dsc: false, label: "FRL 5 (40G)"},
        {frl: 4, gbps: 32, dsc: false, label: "FRL 4 (32G)"},
        {frl: 3, gbps: 24, dsc: true, label: "FRL 3 (24G) + DSC"},
        {frl: 2, gbps: 18, dsc: true, label: "FRL 2 (18G) + DSC"},
    ];
    const STATUS_META = Object.freeze({
        baseline: Object.freeze({text: "Current baseline", cls: "status-badge"}),
        pending: Object.freeze({text: "Pending", cls: "status-badge"}),
        testing: Object.freeze({text: "Testing\u2026", cls: "status-badge badge-warn"}),
        kept: Object.freeze({text: "Kept", cls: "status-badge badge-match"}),
        reverted: Object.freeze({text: "Reverted", cls: "status-badge badge-warn"}),
        failed: Object.freeze({text: "Failed", cls: "status-badge badge-error"}),
    });

    function cloneOps(ops) {
        return JSON.parse(JSON.stringify(ops));
    }

    function baseRefreshForMode(doc, pref) {
        const modes = Array.isArray(doc?.modes) ? doc.modes : [];
        let maxMatching = 0;
        for (const row of modes) {
            const sig = row?.signal;
            if (!sig) continue;
            if (sig.width === pref.width && sig.height === pref.height) {
                maxMatching = Math.max(maxMatching, Number(sig.ceiling_hz || sig.rate || sig.hz || 0));
            }
        }
        return maxMatching > 0 ? maxMatching : Number(pref.hz || 60);
    }

    function findDisplayIdAdaptiveSync(doc, displayIdExtensions) {
        for (const ext of displayIdExtensions(doc, {major: 2})) {
            const bands = Array.isArray(ext?.decoded?.adaptive_sync) ? ext.decoded.adaptive_sync : [];
            const band = bands.find(b => Number(b?.max_hz || 0) > 0) || null;
            if (band) {
                return {extension: ext.index, band};
            }
        }
        return null;
    }

    function canLaunchWizard(id, doc) {
        if (typeof window.WIZARD_ELIGIBILITY === "function") {
            return window.WIZARD_ELIGIBILITY(id, doc) === "";
        }
        return Boolean(window.WIZARDS?.[id]);
    }

    function buildRefreshSteps(doc, expandRange, ui) {
        const pref = ui.preferredTiming(doc);
        const startHz = Math.max(24, Math.round(baseRefreshForMode(doc, pref)));
        const range = doc?.base?.display_range_limits || null;
        const revision = doc?.base?.edid_revision ?? 3;
        const seen = new Set();
        const steps = [];

        for (const offset of REFRESH_OFFSETS) {
            const hz = Math.min(1000, Math.max(24, Math.round(startHz + offset)));
            if (seen.has(hz)) continue;
            seen.add(hz);

            const ops = [{
                type: "program_timing",
                params: {
                    target: "auto",
                    method: "cvt-rb2",
                    width: pref.width,
                    height: pref.height,
                    refresh_hz: hz,
                    interlaced: false,
                },
            }];
            let rangeNote = "";
            if (range && expandRange) {
                const updates = ui.estimateRangeUpdates(range, revision, pref.width, pref.height, hz);
                if (updates) {
                    ops.push({type: "set_display_range_limits", params: updates});
                    const parts = [];
                    if (updates.max_v_rate_hz != null) parts.push(`V ${updates.max_v_rate_hz} Hz`);
                    if (updates.max_h_rate_khz != null) parts.push(`H ${updates.max_h_rate_khz} kHz`);
                    if (updates.max_pixel_clock_mhz != null) parts.push(`clk ${updates.max_pixel_clock_mhz} MHz`);
                    rangeNote = ` \u00b7 + range (${parts.join(", ")})`;
                }
            }
            steps.push({
                id: `refresh-${hz}`,
                label: `${pref.width} \u00d7 ${pref.height} @ ${hz} Hz`,
                detail: `CVT-RB2${offset === 0 ? " baseline" : ` (+${hz - startHz} Hz)`}${rangeNote}`,
                rank: hz,
                isBaseline: false,
                ops,
            });
        }
        return {steps, emptyNote: "", emptyActions: []};
    }

    function buildVrrEmptyActions(doc, ui) {
        const actions = [];
        if (ui.switchWizard && canLaunchWizard("fix-vrr-range", doc)) {
            actions.push({label: "Adjust variable refresh", onClick: () => ui.switchWizard("fix-vrr-range")});
        }
        if (ui.switchWizard && canLaunchWizard("displayport-link", doc)) {
            actions.push({label: "DisplayPort & DisplayID", onClick: () => ui.switchWizard("displayport-link")});
        }
        if (ui.jumpToExpert) {
            actions.push({label: "Open Expert \u2192 Extensions", onClick: () => ui.jumpToExpert("extensions")});
        }
        return actions;
    }

    function buildVrrFloorSteps(doc, ui) {
        const vendors = ui.findVendorTargets(doc);
        const vrrForumMatch = vendors.forums.find(m => m.decoded?.vrr_enabled) || null;
        const vrrForum = vrrForumMatch?.decoded || null;
        const freesyncMatch = vendors.freesyncs.find(
            m => m.decoded?.freesync_supported
                && Number(m.decoded.min_refresh_rate_hz) > 0
                && Number(m.decoded.max_refresh_rate_hz) > 0,
        ) || null;
        const freesync = freesyncMatch?.decoded || null;
        const didAdaptive = findDisplayIdAdaptiveSync(doc, ui.displayIdExtensions);

        if (!vrrForum && !freesync && !didAdaptive) {
            const unsupportedNote = (vendors.forumTooNew || vendors.freesyncTooNew)
                ? "No editable HDMI VRR (v1), AMD FreeSync (v1\u2013v3), or DisplayID 2.x Adaptive-Sync block was found in this EDID. Try the Refresh ceiling ladder or inspect VRR blocks below."
                : "No HDMI VRR, AMD FreeSync, or DisplayID 2.x Adaptive-Sync block found in this EDID. Try the Refresh ceiling ladder or add a VRR block below.";
            return {
                steps: [],
                emptyNote: unsupportedNote,
                emptyActions: buildVrrEmptyActions(doc, ui),
            };
        }

        const steps = [];
        for (const floorHz of VRR_FLOORS) {
            const ops = [];
            const detailParts = [];
            let targetCount = 0;
            let changedCount = 0;

            if (vrrForum) {
                const maxHz = Number(vrrForum.vrr_max_hz || 0);
                if (maxHz === 0 || maxHz >= floorHz) {
                    targetCount++;
                    if (Number(vrrForum.vrr_min_hz) !== floorHz) changedCount++;
                    ops.push(ui.withCtaTarget({
                        type: "set_hdmi_forum_features",
                        params: {
                            vrr_min_hz: floorHz,
                            vrr_max_hz: maxHz > 0 ? maxHz : 0,
                        },
                    }, vrrForumMatch));
                    detailParts.push(`HDMI VRR ${floorHz}\u2013${maxHz > 0 ? maxHz + " Hz" : "active mode"}`);
                }
            }
            if (freesync) {
                const maxHz = Number(freesync.max_refresh_rate_hz || 0);
                if (maxHz >= floorHz) {
                    targetCount++;
                    if (Number(freesync.min_refresh_rate_hz) !== floorHz) changedCount++;
                    ops.push(ui.withCtaTarget({
                        type: "set_freesync_range",
                        params: {
                            min_hz: floorHz,
                            max_hz: maxHz,
                        },
                    }, freesyncMatch));
                    detailParts.push(`FreeSync ${floorHz}\u2013${maxHz} Hz`);
                }
            }
            if (didAdaptive) {
                const maxHz = Number(didAdaptive.band.max_hz || 0);
                if (maxHz >= floorHz) {
                    targetCount++;
                    if (Number(didAdaptive.band.min_hz) !== floorHz) changedCount++;
                    const didParams = {
                        index: didAdaptive.band.slot ?? 0,
                        min_hz: floorHz,
                        max_hz: maxHz,
                    };
                    if (didAdaptive.band.record_index != null) {
                        didParams.record_index = didAdaptive.band.record_index;
                    }
                    ops.push({
                        type: "set_displayid_adaptive_sync",
                        extension: didAdaptive.extension,
                        params: didParams,
                    });
                    detailParts.push(`DisplayID Adaptive-Sync ${floorHz}\u2013${maxHz} Hz`);
                }
            }
            if (!ops.length) continue;
            steps.push({
                id: `vrr-floor-${floorHz}`,
                label: `VRR floor ${floorHz} Hz`,
                detail: detailParts.join(" \u00b7 "),
                rank: -floorHz,
                isBaseline: targetCount > 0 && changedCount === 0,
                ops,
            });
        }
        if (!steps.length) {
            return {
                steps: [],
                emptyNote: "Existing VRR maximum refresh is too low for the 48\u201330 Hz floor ladder steps.",
                emptyActions: buildVrrEmptyActions(doc, ui),
            };
        }
        return {steps, emptyNote: "", emptyActions: []};
    }

    function buildFrlDscSteps(doc, ui) {
        const vendors = ui.findVendorTargets(doc);
        const forumMatch = vendors.forum;
        const forum = forumMatch?.decoded || null;
        if (!forum) {
            const actions = [];
            if (ui.switchWizard && canLaunchWizard("hdmi-link-dsc", doc)) {
                actions.push({label: "HDMI link & DSC tuning", onClick: () => ui.switchWizard("hdmi-link-dsc")});
            }
            if (ui.jumpToExpert) {
                actions.push({label: "Open Expert \u2192 Extensions", onClick: () => ui.jumpToExpert("extensions")});
            }
            return {
                steps: [],
                emptyNote: vendors.forumTooNew
                    ? "Only an unsupported HDMI Forum block version (not v1) was found in this EDID. Inspect it in Expert \u2192 Extensions."
                    : "No HDMI Forum block found in this EDID. Add one via HDMI link & DSC tuning or Expert \u2192 Extensions to probe FRL/DSC rates.",
                emptyActions: actions,
            };
        }
        const currentFrl = Number(forum.max_frl_rate || 0);
        const currentTmds = Number(forum.max_tmds_character_rate_mhz || 0);
        const dscDefaults = ui.defaultDscParams(forum);
        const hasResidualDsc = Boolean(
            forum.dsc_1p2
            || forum.dsc_native_420
            || forum.dsc_all_bpp
            || forum.dsc_16bpc
            || forum.dsc_12bpc
            || forum.dsc_10bpc
            || Number(forum.dsc_frl_rate || 0) > 0
            || Number(forum.dsc_max_slices_code || 0) > 0
            || Number(forum.dsc_max_chunk_code || 0) > 0
            || Number(forum.dsc_max_chunk_kib || 0) > 0,
        );

        const steps = FRL_LADDER.map(entry => {
            const needs600Tmds = entry.frl >= 2 && currentTmds !== 600;
            const params = {
                max_frl_rate: entry.frl,
                scdc_present: true,
                dsc_1p2: entry.dsc,
            };
            if (needs600Tmds) {
                params.max_tmds_character_rate_mhz = 600;
            }
            if (entry.dsc) {
                params.dsc_frl_rate = entry.frl;
                Object.assign(params, dscDefaults);
            }
            const isBaseline = (
                currentFrl === entry.frl
                && Boolean(forum.scdc_present) === true
                && !needs600Tmds
                && (entry.dsc
                    ? (
                        Boolean(forum.dsc_1p2) === true
                        && Number(forum.dsc_frl_rate || 0) === entry.frl
                        && Number(forum.dsc_max_slices_code || 0) === params.dsc_max_slices
                        && Number(forum.dsc_max_chunk_kib || 0) === params.dsc_max_chunk_kb
                        && Boolean(forum.dsc_10bpc) === Boolean(params.dsc_10bpc)
                        && Boolean(forum.dsc_12bpc) === Boolean(params.dsc_12bpc)
                        && Boolean(forum.dsc_16bpc) === Boolean(params.dsc_16bpc)
                        && Boolean(forum.dsc_native_420) === Boolean(params.dsc_native_420)
                        && Boolean(forum.dsc_all_bpp) === Boolean(params.dsc_all_bpp)
                    )
                    : !hasResidualDsc)
            );
            const aboveNote = entry.frl > currentFrl ? " (above current max)" : "";
            const tmdsNote = needs600Tmds ? " \u00b7 TMDS 600 MHz" : "";
            return {
                id: `frl-${entry.frl}-${entry.dsc ? "dsc" : "raw"}`,
                label: entry.label,
                detail: `${entry.gbps} Gbit/s \u00b7 ${entry.dsc ? "DSC 1.2 enabled" : "Uncompressed (DSC off)"}${tmdsNote}${aboveNote}`,
                rank: entry.frl,
                isBaseline,
                ops: [ui.withCtaTarget({type: "set_hdmi_forum_features", params}, forumMatch)],
            };
        });
        return {steps, emptyNote: "", emptyActions: []};
    }

    function formatSignalSummary(result) {
        if (!result || typeof result !== "object") return "\u2014";
        if (typeof result.signal_summary === "string" && result.signal_summary.trim()) {
            return result.signal_summary.trim();
        }
        const sig = result.signal_after || result.signal || result.trial?.signal_after || null;
        if (!sig || typeof sig !== "object") return "\u2014";
        const parts = [];
        if (sig.width != null && sig.height != null) {
            const hz = sig.refresh_hz != null && Number.isFinite(Number(sig.refresh_hz))
                ? ` @ ${Number(Number(sig.refresh_hz).toFixed(2))} Hz`
                : "";
            parts.push(`${sig.width}\u00d7${sig.height}${hz}`);
        }
        if (sig.bpc != null || sig.pixel_format) {
            parts.push([sig.bpc != null ? `${sig.bpc}-bit` : "", sig.pixel_format || ""].filter(Boolean).join(" "));
        }
        if (sig.dsc_active === true) parts.push("DSC");
        if (sig.vrr_active === true) parts.push("VRR");
        if (sig.link_rate) parts.push(String(sig.link_rate));
        return parts.length ? parts.join(" \u00b7 ") : "\u2014";
    }

    function classifyOutcome(result) {
        const raw = String(result?.outcome ?? result?.state ?? result?.status ?? "").trim().toLowerCase();
        if (result?.cancelled || raw === "cancelled" || raw === "canceled") return "cancelled";
        if (raw === "kept") return "kept";
        if (raw === "reverted") return "reverted";
        if (raw === "failed" || raw === "rollback_failed" || raw === "error") return "failed";
        return "failed";
    }

    function applyActionPhrase(isModal) {
        return isModal ? "Review and apply" : "Use Apply to browser copy";
    }

    function liveTestAvailability(ui, hasKeptStep) {
        const isModal = Boolean(ui?.isModal);
        const ws = window.EDIDWIZ?.workspace;
        if (!ws || typeof ws.applyAndTestCandidate !== "function") {
            return {
                ok: false,
                reason: isModal
                    ? "Direct live trial runner is unavailable here. Click Preview step, then Review and apply to your browser copy before testing on display."
                    : "Direct live trial runner is unavailable here. Click Preview step, Use Apply to browser copy, and click Test on display.",
            };
        }
        const snap = typeof ws.snapshot === "function" ? ws.snapshot() : null;
        const connector = snap?.origin?.connector || "";
        if (!connector) {
            return {
                ok: false,
                reason: isModal
                    ? "Offline or unbound source. Click Preview step, then Review and apply to your browser copy (or read a connected display to test live)."
                    : "Offline or unbound source. Click Preview step and Use Apply to browser copy (or read a connected display to test live).",
            };
        }
        const reason = typeof ws.readyReason === "function" ? ws.readyReason() : "";
        const bound = typeof ws.isBound === "function" ? ws.isBound() : true;
        const ready = typeof ws.readyForDevice === "function" ? ws.readyForDevice() : bound;
        const trialStatus = typeof ws.trialStatus === "function" ? ws.trialStatus() : null;
        const keptOnConnector = Boolean(trialStatus?.kept_connectors?.includes?.(connector));

        if (reason === "trial_active" || reason === "trial_action" || trialStatus?.active) {
            return {
                ok: false,
                reason: "Another display trial is currently active. Resolve it in the bottom trial bar before testing another step.",
            };
        }
        if (reason === "trial_unknown" || trialStatus?.unknown) {
            return {
                ok: false,
                reason: "Display trial status could not be checked. Use Recheck trials in the bottom bar before testing another step.",
            };
        }
        if (reason === "marked_for_removal") {
            return {
                ok: false,
                reason: `${connector} is marked for removal in Saved copies. Undo the removal mark before testing live.`,
            };
        }
        if (reason === "different_connector_selected") {
            return {
                ok: false,
                reason: `Connector selector changed away from ${connector}. Switch back to ${connector} or re-read it to test live.`,
            };
        }
        if (reason === "loading") {
            return {
                ok: false,
                reason: `Re-verifying ${connector}\u2026 wait a moment before testing another step.`,
            };
        }
        if (!bound || !ready || reason === "invalidated") {
            if (keptOnConnector || hasKeptStep) {
                return {
                    ok: false,
                    reason: `A kept temporary override is active on ${connector}, so the display is now unbound from this ladder's baseline. Restore the previous EDID in Display trials (or re-read ${connector}) before testing another step, or click Load best winner and ${applyActionPhrase(isModal)}.`,
                };
            }
            return {
                ok: false,
                reason: isModal
                    ? `Offline or unbound source (${connector} must be re-read to test live). Click Preview step, then Review and apply to your browser copy.`
                    : `Offline or unbound source (${connector} must be re-read to test live). Click Preview step and Use Apply to browser copy.`,
            };
        }
        return {ok: true, reason: ""};
    }

    function describeOp(op) {
        const p = op?.params || {};
        switch (op?.type) {
            case "program_timing":
                return `Timing: ${p.width} \u00d7 ${p.height} @ ${Number(Number(p.refresh_hz || 0).toFixed(2))} Hz (${p.method || "cvt-rb2"})`;
            case "set_display_range_limits": {
                const parts = [];
                if (p.max_v_rate_hz != null) parts.push(`V max ${p.max_v_rate_hz} Hz`);
                if (p.max_h_rate_khz != null) parts.push(`H max ${p.max_h_rate_khz} kHz`);
                if (p.max_pixel_clock_mhz != null) parts.push(`clock ${p.max_pixel_clock_mhz} MHz`);
                return "Display Range Limits: " + (parts.join(", ") || "updated");
            }
            case "set_hdmi_forum_features": {
                const parts = [];
                if (p.vrr_min_hz != null) {
                    parts.push(`VRR ${p.vrr_min_hz}\u2013${p.vrr_max_hz > 0 ? p.vrr_max_hz + " Hz" : "active mode"}`);
                }
                if (p.max_frl_rate != null) parts.push(`Max FRL ${p.max_frl_rate}`);
                if (p.max_tmds_character_rate_mhz != null) parts.push(`TMDS ${p.max_tmds_character_rate_mhz} MHz`);
                if (p.dsc_1p2 === true) parts.push("DSC 1.2 on");
                else if (p.dsc_1p2 === false) parts.push("DSC 1.2 off");
                return "HDMI Forum: " + (parts.join(" \u00b7 ") || "updated");
            }
            case "set_freesync_range":
                return `AMD FreeSync: ${p.min_hz}\u2013${p.max_hz} Hz`;
            case "set_displayid_adaptive_sync":
                return `DisplayID Adaptive-Sync: ${p.min_hz}\u2013${p.max_hz} Hz`;
            default:
                return String(op?.type || "edit");
        }
    }

    window.registerWizard({
        id: "probe-ladder",
        title: "Guided limit ladder",
        reviewTitle: "the selected ladder step",
        description: "Step through refresh, VRR floor, or FRL/DSC candidates one reversible trial at a time.",
        allowLiveTrials: true,
        preserveOnTrialRefresh: true,
        checkEligibility() {
            return "";
        },
        build({root, doc, ui}) {
            const {add, button, group, select, check} = ui;
            const range = doc?.base?.display_range_limits || null;
            const pref = ui.preferredTiming(doc);
            const baselineHex = window.EDIDWIZ?.workspace?.snapshot?.()?.data?.edid_hex || null;

            const controlsBox = group(
                root,
                "Ladder preset",
                "Each step is tested independently against your starting EDID only when you click Test step (never auto-chained).",
            );
            const kind = select(controlsBox, "ladder-kind", "Ladder preset", [
                ["refresh", "Refresh ceiling ladder"],
                ["vrr_floor", "VRR floor / LFC finder"],
                ["frl_dsc", "Cable / DSC FRL ladder"],
            ], {value: "refresh"});

            const expandRange = check(
                controlsBox,
                "ladder-expand-range",
                "Expand Display Range Limits when needed (refresh ladder)",
                Boolean(range),
                {
                    note: range
                        ? `Current limits: ${range.min_v_rate_hz}\u2013${range.max_v_rate_hz} Hz \u00b7 ${range.min_h_rate_khz}\u2013${range.max_h_rate_khz} kHz \u00b7 ${range.max_pixel_clock_mhz} MHz`
                        : "This EDID has no Display Range Limits descriptor.",
                },
            );
            if (!range) {
                expandRange.checked = false;
                expandRange.disabled = true;
            }

            const modeNote = add(controlsBox, "p", "", "wiz-help");
            const availabilityNote = add(controlsBox, "p", "", "wiz-warning");
            availabilityNote.hidden = true;

            const statusBanner = add(root, "p", "", "wiz-help probe-ladder-status");
            statusBanner.setAttribute("role", "status");
            statusBanner.setAttribute("aria-live", "polite");
            statusBanner.hidden = true;

            const winnerBox = add(root, "div", null, "wiz-summary probe-ladder-winner");
            winnerBox.hidden = true;
            const winnerText = add(winnerBox, "strong", "");
            const winnerSignal = add(winnerBox, "p", "", "wiz-help");
            const winnerActions = add(winnerBox, "div", null, "wiz-chips");
            const loadWinnerBtn = add(winnerActions, "button", "Load best winner", "mod-btn mod-btn-primary mod-btn-small");
            loadWinnerBtn.type = "button";

            const tableBox = group(root, "Candidate steps");
            const emptyBox = add(tableBox, "div", null, "wiz-stack probe-ladder-empty");
            emptyBox.hidden = true;
            const emptyMsg = add(emptyBox, "p", "", "wiz-warning");
            const emptyActions = add(emptyBox, "div", null, "wiz-chips");
            const tableWrap = add(tableBox, "div", null, "probe-ladder-table-wrap");
            const table = add(tableWrap, "table", null, "probe-ladder-table diff-table");
            const thead = add(table, "thead");
            const headRow = add(thead, "tr");
            for (const heading of ["Step", "Candidate", "Status", "Signal", "Actions"]) {
                add(headRow, "th", heading);
            }
            const tbody = add(table, "tbody");

            let currentSteps = [];
            let currentEmptyActions = [];
            let selectedStepId = null;
            let testingStepId = null;
            const statesByLadder = new Map();

            function currentLadderKey() {
                return kind.value === "refresh"
                    ? `${kind.value}:${Boolean(range && expandRange.checked)}`
                    : kind.value;
            }

            function ladderStore(key = currentLadderKey()) {
                if (!statesByLadder.has(key)) {
                    statesByLadder.set(key, {
                        stepStates: new Map(),
                        selectedStepId: null,
                    });
                }
                return statesByLadder.get(key);
            }

            function stateFor(stepId, store = ladderStore()) {
                if (!store.stepStates.has(stepId)) {
                    store.stepStates.set(stepId, {status: "pending", signal: "\u2014", note: ""});
                }
                return store.stepStates.get(stepId);
            }

            function hasAnyKeptStep() {
                for (const store of statesByLadder.values()) {
                    for (const st of store.stepStates.values()) {
                        if (st?.status === "kept") return true;
                    }
                }
                return false;
            }

            function bestWinner(store = ladderStore()) {
                let best = null;
                for (const step of currentSteps) {
                    if (step.isBaseline) continue;
                    const st = store.stepStates.get(step.id);
                    if (st?.status !== "kept") continue;
                    if (!best || step.rank > best.rank) best = step;
                }
                return best;
            }

            function setStatus(text, isWarning = false) {
                statusBanner.textContent = text;
                statusBanner.className = isWarning
                    ? "wiz-warning probe-ladder-status"
                    : "wiz-help probe-ladder-status";
                statusBanner.hidden = !text;
            }

            function syncControls() {
                const busy = testingStepId !== null;
                const kindValue = kind.value;
                const rangeWrapper = expandRange.closest(".wiz-field");
                if (rangeWrapper) rangeWrapper.hidden = kindValue !== "refresh";
                kind.disabled = busy;
                expandRange.disabled = busy || !range || kindValue !== "refresh";
                loadWinnerBtn.disabled = busy || !bestWinner();
            }

            function updateAvailabilityBanner() {
                const avail = liveTestAvailability(ui, hasAnyKeptStep());
                availabilityNote.textContent = avail.reason;
                availabilityNote.hidden = avail.ok;
                return avail;
            }

            function previewStep(step) {
                if (testingStepId !== null || step.isBaseline) return;
                selectedStepId = step.id;
                ladderStore().selectedStepId = step.id;
                renderSteps();
                setStatus(
                    ui.isModal
                        ? `Selected "${step.label}" for preview. Click Review changes to review and apply.`
                        : `Selected "${step.label}" for preview. Use Apply to browser copy (or Test on display).`,
                );
                ui.requestLivePreview?.({modal: true});
            }

            async function testStep(step) {
                if (testingStepId !== null || step.isBaseline) return;
                const avail = updateAvailabilityBanner();
                if (!avail.ok) {
                    previewStep(step);
                    setStatus(avail.reason, true);
                    window.EDIDWIZ?.workspace?.notify?.(avail.reason, "warning");
                    return;
                }
                const ws = window.EDIDWIZ.workspace;
                const store = ladderStore();
                const prevSelectedStepId = selectedStepId;
                const st = stateFor(step.id, store);
                const prevState = {status: st.status, signal: st.signal, note: st.note};

                selectedStepId = step.id;
                store.selectedStepId = step.id;
                testingStepId = step.id;
                st.status = "testing";
                st.note = "";
                setStatus(`Testing "${step.label}" as a reversible live trial\u2026`);
                syncControls();
                renderSteps();

                try {
                    const result = await ws.applyAndTestCandidate(cloneOps(step.ops), {
                        label: step.label,
                        baselineHex,
                        allowExperimental: false,
                    });
                    const outcome = classifyOutcome(result);
                    if (outcome === "cancelled") {
                        st.status = prevState.status === "testing" ? "pending" : prevState.status;
                        st.signal = prevState.signal;
                        st.note = prevState.note;
                        selectedStepId = prevSelectedStepId;
                        store.selectedStepId = prevSelectedStepId;
                        const reason = String(result?.error || result?.message || "").trim();
                        if (controlsBox.isConnected) {
                            setStatus(reason || `Trial cancelled for "${step.label}" \u2014 step not tested.`);
                        }
                    } else {
                        st.status = outcome;
                        st.signal = formatSignalSummary(result);
                        st.note = String(result?.error || result?.message || "").trim();
                        if (controlsBox.isConnected) {
                            if (outcome === "kept") {
                                setStatus(`Kept "${step.label}". Negotiated signal: ${st.signal}.`);
                            } else if (outcome === "reverted") {
                                setStatus(`Reverted "${step.label}".`, true);
                            } else {
                                setStatus(st.note || `Trial failed for "${step.label}".`, true);
                            }
                        }
                    }
                } catch (err) {
                    if (err?.data?.code === "polkit_cancelled" || err?.name === "AbortError") {
                        st.status = prevState.status === "testing" ? "pending" : prevState.status;
                        st.signal = prevState.signal;
                        st.note = prevState.note;
                        selectedStepId = prevSelectedStepId;
                        store.selectedStepId = prevSelectedStepId;
                        if (controlsBox.isConnected) {
                            setStatus("Authentication cancelled \u2014 step not tested.");
                        }
                    } else {
                        st.status = "failed";
                        st.note = err?.message || "Trial failed.";
                        if (controlsBox.isConnected) {
                            setStatus(`"${step.label}" failed: ${st.note}`, true);
                        }
                    }
                } finally {
                    testingStepId = null;
                    if (controlsBox.isConnected) {
                        syncControls();
                        updateAvailabilityBanner();
                        renderSteps();
                    }
                }
            }

            loadWinnerBtn.addEventListener("click", () => {
                if (testingStepId !== null) return;
                const winner = bestWinner();
                if (!winner) return;
                previewStep(winner);
                setStatus(
                    ui.isModal
                        ? `Loaded best winner "${winner.label}". Review and apply to keep it.`
                        : `Loaded best winner "${winner.label}". Use Apply to browser copy to keep it.`,
                );
            });

            function renderEmptyState() {
                emptyActions.replaceChildren();
                for (const action of currentEmptyActions) {
                    const btn = button(emptyActions, action.label, action.onClick);
                    btn.disabled = testingStepId !== null;
                }
                emptyActions.hidden = emptyActions.childElementCount === 0;
            }

            function renderSteps() {
                tbody.replaceChildren();
                const hasSteps = currentSteps.length > 0;
                tableWrap.hidden = !hasSteps;
                emptyBox.hidden = hasSteps;
                if (!hasSteps) {
                    renderEmptyState();
                }

                const store = ladderStore();
                const winner = bestWinner(store);
                winnerBox.hidden = !winner;
                if (winner) {
                    const wst = stateFor(winner.id, store);
                    winnerText.textContent = `Best passing step: ${winner.label}`;
                    winnerSignal.textContent = wst.signal && wst.signal !== "\u2014"
                        ? `Negotiated signal: ${wst.signal}`
                        : winner.detail;
                }
                syncControls();

                for (const step of currentSteps) {
                    const st = stateFor(step.id, store);
                    const meta = step.isBaseline
                        ? STATUS_META.baseline
                        : (STATUS_META[st.status] || STATUS_META.pending);
                    const tr = add(tbody, "tr", null, "probe-ladder-row");
                    tr.dataset.stepId = step.id;
                    if (step.isBaseline) tr.classList.add("probe-ladder-row-baseline");
                    if (step.id === selectedStepId && !step.isBaseline) tr.classList.add("probe-ladder-row-active");
                    if (winner && step.id === winner.id) tr.classList.add("probe-ladder-row-winner");

                    add(tr, "td", step.label);
                    const detailTd = add(tr, "td", step.detail);
                    if (!step.isBaseline && st.note) {
                        add(detailTd, "div", st.note, "wiz-help");
                    }

                    const statusTd = add(tr, "td");
                    add(statusTd, "span", meta.text, meta.cls);

                    add(tr, "td", step.isBaseline ? "\u2014" : (st.signal || "\u2014"));

                    const actionTd = add(tr, "td");
                    const btns = add(actionTd, "div", null, "wiz-chips probe-ladder-actions");
                    const previewBtn = add(btns, "button", "Preview step", "mod-btn mod-btn-secondary mod-btn-small");
                    previewBtn.type = "button";
                    previewBtn.disabled = testingStepId !== null || Boolean(step.isBaseline);
                    if (step.isBaseline) {
                        previewBtn.title = "This step already matches the current baseline EDID.";
                    }
                    previewBtn.addEventListener("click", () => previewStep(step));

                    const testBtn = add(btns, "button", "Test step", "mod-btn mod-btn-primary mod-btn-small");
                    testBtn.type = "button";
                    testBtn.disabled = testingStepId !== null || Boolean(step.isBaseline);
                    if (step.isBaseline) {
                        testBtn.title = "This step already matches the current baseline EDID.";
                    }
                    testBtn.addEventListener("click", () => {
                        testStep(step);
                    });
                }
            }

            function rebuildLadder() {
                if (testingStepId !== null) return;
                setStatus("");
                const kindValue = kind.value;

                let built;
                if (kindValue === "refresh") {
                    const startHz = Math.round(baseRefreshForMode(doc, pref));
                    modeNote.textContent = `Base mode: ${pref.width} \u00d7 ${pref.height} \u00b7 starting from ${startHz} Hz (CVT-RB2 reduced blanking).`;
                    built = buildRefreshSteps(doc, Boolean(range && expandRange.checked), ui);
                } else if (kindValue === "vrr_floor") {
                    modeNote.textContent = "Steps the VRR / FreeSync / DisplayID Adaptive-Sync lower bound from 48 Hz down toward 30 Hz while keeping the current upper limit.";
                    built = buildVrrFloorSteps(doc, ui);
                } else {
                    modeNote.textContent = "Steps HDMI FRL link bandwidth down from 48 Gbit/s (FRL 6) to 18 Gbit/s (FRL 2) + DSC 1.2.";
                    built = buildFrlDscSteps(doc, ui);
                }

                currentSteps = built.steps;
                currentEmptyActions = built.emptyActions || [];
                emptyMsg.textContent = built.emptyNote;

                const store = ladderStore();
                const savedStep = currentSteps.find(s => s.id === store.selectedStepId && !s.isBaseline) || null;
                selectedStepId = savedStep ? savedStep.id : null;
                store.selectedStepId = selectedStepId;

                syncControls();
                updateAvailabilityBanner();
                renderSteps();
                if (selectedStepId !== null) {
                    const restoredId = selectedStepId;
                    Promise.resolve().then(() => {
                        if (controlsBox.isConnected && testingStepId === null && selectedStepId === restoredId) {
                            ui.requestLivePreview?.({modal: true});
                        }
                    });
                }
            }

            function onExternalStateChange() {
                if (!controlsBox.isConnected) {
                    document.removeEventListener("edid-workspace-change", onExternalStateChange);
                    document.removeEventListener("edid-trial-change", onExternalStateChange);
                    return;
                }
                if (testingStepId !== null) return;
                updateAvailabilityBanner();
            }

            document.addEventListener("edid-workspace-change", onExternalStateChange);
            document.addEventListener("edid-trial-change", onExternalStateChange);
            kind.addEventListener("change", rebuildLadder);
            expandRange.addEventListener("change", rebuildLadder);
            rebuildLadder();

            return {
                collect() {
                    if (!currentSteps.length) {
                        throw new Error(emptyMsg.textContent || "No ladder steps are available for this EDID.");
                    }
                    const selected = currentSteps.find(s => s.id === selectedStepId);
                    if (!selected) {
                        throw new Error("Click Preview step on a ladder row first.");
                    }
                    if (selected.isBaseline) {
                        throw new Error("This step already matches the current baseline EDID. Choose another step.");
                    }
                    return cloneOps(selected.ops);
                },
                summarize(parent, result, steps) {
                    const selected = currentSteps.find(s => s.id === selectedStepId);
                    add(parent, "strong", selected ? selected.label : "Selected ladder step");
                    for (const op of steps || []) {
                        add(parent, "p", describeOp(op));
                    }
                    const outRange = result?.base?.display_range_limits;
                    if (outRange && (steps || []).some(op => op?.type === "set_display_range_limits")) {
                        add(
                            parent,
                            "p",
                            `Resulting range limits: ${outRange.min_v_rate_hz}\u2013${outRange.max_v_rate_hz} Hz \u00b7 ` +
                            `${outRange.min_h_rate_khz}\u2013${outRange.max_h_rate_khz} kHz \u00b7 ${outRange.max_pixel_clock_mhz} MHz`,
                            "wiz-help",
                        );
                    }
                },
            };
        },
    });
})();
