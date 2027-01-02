/* The server owns activation, timeout and rollback. Decisions always name a specific trial. */
(() => {
    "use strict";
    const api = window.EDIDWIZ ||= {};

    api.createWorkspaceTrials = function ({
        run, notify, snapshot, fresh, reviewDelivery, post, request, ui, readyForDevice, hasPending, invalidate, updateControls,
    }) {
        const byId = id => document.getElementById(id);
        const statusButton = byId("trial-status-btn");
        const running = new Set(["starting", "pending", "keeping", "reverting"]);
        const signalStates = new Set(["pending", "kept", "reverted"]);
        const finishedSignalStates = new Set(["kept", "reverted", "failed", "rollback_failed"]);
        const polkitCancelledMessage = "Authentication was cancelled. No changes were made.";
        const messages = {
            starting: "Waiting for Linux to report the new EDID.",
            keeping: "Rechecking the reported EDID without another mode scan.",
            reverting: "Restoring the previous state.",
            kept: "The temporary override was kept. Linux reported the requested EDID. Stopping the server clears in-browser restore controls — restore before installing permanently at startup.",
            reverted: "The server restored the previous EDID settings. Check the picture.",
            failed: "The display trial failed.",
            rollback_failed: "Recovery failed. Check the display and override status before trying to restore a backup.",
        };
        const panel = ui.node("dialog", null, "modal-dialog workspace-dialog");
        panel.id = "trial-dialog";
        panel.setAttribute("aria-labelledby", "trial-title");
        const title = ui.node("h2", "Display trial", "modal-title");
        title.id = "trial-title";
        const close = ui.button("Close", () => panel.close(), "mod-btn mod-btn-secondary");
        close.autofocus = true;
        const header = ui.node("div", null, "modal-header");
        header.append(title, close);
        const body = ui.node("div", null, "modal-body");
        const syncErrorBox = ui.node("div", null, "trial-sync-error workspace-warning");
        syncErrorBox.setAttribute("role", "alert");
        syncErrorBox.hidden = true;
        const syncErrorText = ui.node("p", "");
        const syncRetryBtn = ui.button("Retry", () => {
            if (serverStopped) return;
            pollHalted = false;
            retryAttempts = 0;
            lastAnnouncedError = "";
            run(() => synchronize(false));
        }, "mod-btn mod-btn-secondary");
        syncErrorBox.append(syncErrorText, syncRetryBtn);
        body.append(syncErrorBox);
        panel.append(header, body);
        let action = false;
        let displayedStateKey = "";
        let syncing = false;
        let syncSeq = 0;
        let activeSyncGen = -1;
        let unknown = true;
        let lastSyncError = "";
        let lastAnnouncedError = "";
        let pollHalted = false;
        let serverStopped = false;
        let retryAttempts = 0;
        let timer = null;
        let signalPollTimer = null;
        let signalPollBackoffIndex = 0;
        let signalPollTrialId = null;
        let signalRefreshSeq = 0;
        let generation = 0;
        let recent = [];
        const MAX_ARTIFACT_ENTRIES = 64;
        const MAX_RECORDED_PROBE_KEYS = 64;
        const SIGNAL_POLL_DELAYS = [2500, 5000, 10000];
        const cards = new Map();
        const trialStates = new Map();
        const trialArtifacts = new Map();
        const recordedProbeKeys = new Map();
        const settledWaiters = new Map();
        const signalRefreshInFlight = new Set();
        const manualSignalRefreshInFlight = new Set();
        const latestRefreshSeqByTrial = new Map();
        const finishedSignalConnectors = new Set();
        const pendingIdentityActions = [];
        let signalRefreshPending = false;
        const compositorLabels = {
            kde: "KDE",
            sway: "Sway",
            hyprland: "Hyprland",
            gnome: "GNOME",
            x11: "X11",
        };
        const revertReasons = {
            undo: "Reverted by Undo button.",
            shortcut_f8: "Reverted using F8 shortcut.",
            timeout: "Countdown expired — automatically reverted.",
            shutdown: "Reverted during server shutdown.",
        };

        function isPolkitCancelled(error) {
            return error?.data?.code === "polkit_cancelled";
        }

        function showPolkitCancelled() {
            notify(polkitCancelledMessage);
        }

        function hasSignalData(item) {
            return Boolean(item && (item.signal_before || item.signal_after || item.signal_diff));
        }

        function displayLabel(connector, sourceData = null) {
            const current = snapshot();
            const doc = sourceData?.document || (current?.origin?.connector === connector ? current?.data?.document : null);
            const rec = api.statusBar?.status?.(connector);
            const name = doc?.display_name || doc?.base?.monitor_name || rec?.display_name || rec?.monitor_name || "";
            const modes = Array.isArray(doc?.modes) ? doc.modes : [];
            const preferred = modes.find(m => m?.preferred) || modes[0];
            const mode = preferred?.signal?.label || "";
            const extra = [name, mode].filter(Boolean).join(" · ");
            return extra ? `${connector} (${extra})` : connector;
        }

        function installationHeadline(record, connector, sourceData = null) {
            if (typeof record?.human_label === "string" && record.human_label.trim()) {
                return record.human_label.trim();
            }
            const parts = [displayLabel(connector, sourceData)];
            if (record?.installed_at) parts.push(String(record.installed_at));
            if (typeof record?.summary === "string" && record.summary.trim()) {
                parts.push(record.summary.trim());
            }
            return parts.join(" \u00b7 ");
        }

        function techDetails(entries, summary = "Technical details / Terminal fallback", forceOpen = false) {
            const open = forceOpen || !api.workspace?.getCapabilities?.()?.polkit_available;
            if (typeof ui.renderTechnicalDetails === "function") {
                return ui.renderTechnicalDetails(entries, {open, summary});
            }
            const rows = (Array.isArray(entries) ? entries : []).filter(e => e && e[1] != null && String(e[1]) !== "");
            if (!rows.length) return document.createDocumentFragment();
            const details = ui.node("details", null, "technical-details");
            details.open = open;
            details.append(ui.node("summary", summary));
            for (const [label, value] of rows) {
                details.append(ui.node("p", `${label}: ${value}`, "workspace-digest"));
            }
            return details;
        }

        function backupPathRow(labelText, backupPath) {
            const row = ui.node("p", `${labelText} `, "workspace-message");
            row.append(ui.node("code", backupPath, "workspace-digest"));
            if (typeof ui.copyButton === "function") {
                row.append(" ", ui.copyButton(backupPath, "Copy backup path"));
            }
            return row;
        }

        function sameOrigin(a, b) {
            if (!a || !b) return false;
            if (a === b) return true;
            return Boolean(a.connector && a.connector === b.connector && a.original_sha256 === b.original_sha256);
        }

        async function sha256Hex(hex) {
            if (typeof hex !== "string" || !hex || hex.length % 2 !== 0 || !/^[0-9a-f]+$/i.test(hex)) return "";
            if (!window.crypto?.subtle?.digest) return "";
            const bytes = new Uint8Array(hex.length / 2);
            for (let i = 0; i < bytes.length; i++) {
                bytes[i] = Number.parseInt(hex.slice(i * 2, i * 2 + 2), 16);
            }
            const hash = await window.crypto.subtle.digest("SHA-256", bytes);
            return Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, "0")).join("");
        }

        async function rebindCurrentSafe(connector) {
            if (!connector || typeof api.workspace?.rebindCurrent !== "function") return;
            try {
                await api.workspace.rebindCurrent(connector);
            } catch (_) { /* Keep recovery completion intact if rebind cannot run. */ }
        }

        async function flushIdentityActions(order = generation) {
            if (!pendingIdentityActions.length || order !== generation || serverStopped) return;
            const batch = pendingIdentityActions.splice(0, pendingIdentityActions.length);
            const cur = snapshot();
            for (const entry of batch) {
                if (order !== generation || serverStopped) return;
                const {connector, kind, restoredSha} = entry;
                if (!connector) continue;
                api.workspace?.clearIdentity?.(connector);
                if (kind === "reverted" && !action && !unknown && typeof restoredSha === "string" && restoredSha) {
                    const origSha = cur?.origin?.connector === connector ? cur?.origin?.original_sha256 : "";
                    if (!origSha || restoredSha === origSha) {
                        await rebindCurrentSafe(connector);
                        if (order !== generation || serverStopped) return;
                    }
                }
            }
        }

        function summarizeLink(reading) {
            if (!reading || typeof reading !== "object") return null;
            const parts = [];
            if (reading.dp_lanes != null && reading.dp_rate) parts.push(`${reading.dp_lanes}\u00d7 ${reading.dp_rate}`);
            else if (reading.dp_rate) parts.push(String(reading.dp_rate));
            else if (reading.dp_lanes != null) parts.push(`${reading.dp_lanes} lanes`);
            if (reading.link_rate) parts.push(String(reading.link_rate));
            if (reading.link_status) parts.push(String(reading.link_status));
            return parts.length ? [...new Set(parts)].join(" \u00b7 ") : null;
        }

        function summarizeEdidDiff(diff) {
            if (!diff || typeof diff !== "object") return null;
            if (Number.isInteger(diff.total_field_changes) && diff.total_field_changes > 0) {
                return `${diff.total_field_changes} field change${diff.total_field_changes === 1 ? "" : "s"}`;
            }
            if (Number.isInteger(diff.total_byte_changes) && diff.total_byte_changes > 0) {
                return `${diff.total_byte_changes} byte change${diff.total_byte_changes === 1 ? "" : "s"}`;
            }
            return null;
        }

        function formatModeSpec(mode) {
            if (!mode || typeof mode !== "object" || !mode.width || !mode.height) return "";
            const hz = mode.refresh_hz != null && Number.isFinite(Number(mode.refresh_hz))
                ? ` @ ${Number(Number(mode.refresh_hz).toFixed(2))} Hz`
                : "";
            return `${mode.width}\u00d7${mode.height}${hz}`;
        }

        function ensureSentence(text) {
            const clean = typeof text === "string" ? text.trim() : "";
            if (!clean) return "";
            return /[.!?]$/.test(clean) ? clean : `${clean}.`;
        }

        function describeModeSwitch(ms, trialState = "") {
            if (!ms || typeof ms !== "object") return {text: "", severity: "info"};
            const compKey = typeof ms.compositor === "string" ? ms.compositor.trim().toLowerCase() : "";
            const compName = compositorLabels[compKey] || (ms.compositor ? String(ms.compositor) : "");
            const appliedText = formatModeSpec(ms.applied_mode);
            const prevText = formatModeSpec(ms.previous_mode);
            const msg = typeof ms.message === "string" ? ms.message.trim() : "";
            const revertOk = typeof ms.revert_ok === "boolean"
                ? ms.revert_ok
                : (typeof ms.reverted === "boolean" ? ms.reverted : null);
            const revertMsg = typeof ms.revert_message === "string" ? ms.revert_message.trim() : "";
            const rawStatus = typeof ms.status === "string" ? ms.status.trim().toLowerCase() : "";
            const isUncertain = ms.uncertain === true || rawStatus === "uncertain";
            const isFailed = rawStatus === "failed";
            const isApplied = ms.applied === true || rawStatus === "applied";
            const isRevertedTrial = ["reverted", "failed", "rollback_failed"].includes(trialState);

            if (revertOk === false) {
                let text = compName
                    ? `Failed to revert ${compName} compositor mode`
                    : "Failed to revert compositor mode";
                if (prevText) text += ` to ${prevText}`;
                if (revertMsg) text += ` \u2014 ${ensureSentence(revertMsg)}`;
                else text += ".";
                if (!/display settings|manually/i.test(text)) {
                    text += " Restore your previous display mode manually in display settings.";
                }
                return {text, severity: "error"};
            }

            if (revertOk === true && (isRevertedTrial || ms.revert_attempted === true)) {
                let text = compName
                    ? `Restored previous ${compName} compositor mode`
                    : "Restored previous compositor mode";
                if (prevText) text += ` (${prevText})`;
                if (revertMsg && (!prevText || !revertMsg.toLowerCase().includes(prevText.toLowerCase()))) {
                    text += ` \u2014 ${ensureSentence(revertMsg)}`;
                } else {
                    text += ".";
                }
                return {text, severity: "info"};
            }

            if (isUncertain) {
                let text = compName
                    ? `Mode switch via ${compName} timed out (uncertain)`
                    : "Compositor mode switch timed out (uncertain)";
                if (msg) text += ` \u2014 ${ensureSentence(msg)}`;
                else text += ".";
                text += isRevertedTrial
                    ? " The compositor mode may need manual restoration in display settings."
                    : " The compositor mode may have changed; check the picture and display settings.";
                return {text, severity: "warning"};
            }

            if (isFailed) {
                let text = compName ? `Mode switch via ${compName} failed` : "Mode switch failed";
                if (msg) text += `: ${msg}`;
                return {text, severity: "error"};
            }

            if (isApplied) {
                let baseText;
                if (msg && /\b(switched|retrained)\b/i.test(msg)) {
                    baseText = msg;
                } else {
                    baseText = compName ? `Switched mode via ${compName}` : "Switched compositor mode";
                    if (appliedText) baseText += ` (${appliedText})`;
                    if (msg) baseText += ` \u2014 ${msg}`;
                }
                if (isRevertedTrial && revertOk === null) {
                    return {
                        text: `${ensureSentence(baseText)} Previous compositor mode restoration was not confirmed \u2014 check display settings if needed.`,
                        severity: "warning",
                    };
                }
                return {text: baseText, severity: "info"};
            }

            const reason = msg || "unavailable";
            return {text: `Mode switch skipped: ${reason}`, severity: "warning"};
        }

        function formatModeSwitch(ms, trialState = "") {
            return describeModeSwitch(ms, trialState).text;
        }

        function mergeArtifact(mapKey, incoming) {
            if (!mapKey) return;
            const prev = trialArtifacts.get(mapKey);
            const next = prev ? {...prev} : {};
            for (const [k, v] of Object.entries(incoming)) {
                if (v !== undefined && v !== null && v !== "") next[k] = v;
            }
            if (!Object.keys(next).length) return;
            trialArtifacts.delete(mapKey);
            trialArtifacts.set(mapKey, next);
            while (trialArtifacts.size > MAX_ARTIFACT_ENTRIES) {
                const oldestKey = trialArtifacts.keys().next().value;
                if (oldestKey === undefined) break;
                trialArtifacts.delete(oldestKey);
            }
        }

        function rememberRecordedProbeKey(dedupeKey, trialId) {
            recordedProbeKeys.delete(dedupeKey);
            recordedProbeKeys.set(dedupeKey, trialId);
            while (recordedProbeKeys.size > MAX_RECORDED_PROBE_KEYS) {
                const oldestKey = recordedProbeKeys.keys().next().value;
                if (oldestKey === undefined) break;
                recordedProbeKeys.delete(oldestKey);
            }
        }

        function clearTrialArtifacts() {
            trialArtifacts.clear();
        }
        api.clearTrialArtifacts = clearTrialArtifacts;

        function buildArtifactMeta(displayOrPayload, itemSource, diffObj, customLabel) {
            return {
                edid_hex: displayOrPayload?.edid_hex || itemSource?.data?.edid_hex || null,
                original_hex: displayOrPayload?.original_hex || itemSource?.original_hex || null,
                label: customLabel || itemSource?.data?.document?.display_name || null,
                diff_summary: summarizeEdidDiff(diffObj || itemSource?.overallDiff || itemSource?.data?.diff || null),
            };
        }

        function capturePreWriteArtifacts(payload, source, extraMeta = null) {
            if (!payload || typeof payload !== "object" || payload.trial_id) return;
            const customLabel = typeof extraMeta?.label === "string" && extraMeta.label.trim()
                ? extraMeta.label.trim()
                : null;
            if (Array.isArray(payload.displays)) {
                for (let i = 0; i < payload.displays.length; i++) {
                    const display = payload.displays[i];
                    const itemSource = Array.isArray(source) ? source[i] : null;
                    const itemDiff = Array.isArray(extraMeta?.diffs) ? extraMeta.diffs[i] : null;
                    const connector = display?.connector || itemSource?.origin?.connector;
                    const sha = itemSource?.data?.review?.sha256 || itemSource?.edidSha256 || null;
                    if (!connector || !sha) continue;
                    const meta = buildArtifactMeta(display, itemSource, itemDiff, customLabel);
                    mergeArtifact(`${connector}:${sha}`, meta);
                }
                return;
            }
            const connector = payload.connector || source?.origin?.connector;
            const sha = extraMeta?.edidSha256 || source?.data?.review?.sha256 || source?.edidSha256 || null;
            if (!connector || !sha) return;
            const meta = buildArtifactMeta(payload, source, extraMeta?.diff || null, customLabel);
            mergeArtifact(`${connector}:${sha}`, meta);
        }

        function captureTrialArtifacts(result, payload, source, extraMeta = null) {
            if (!result || typeof result !== "object") return;
            const customLabel = typeof extraMeta?.label === "string" && extraMeta.label.trim()
                ? extraMeta.label.trim()
                : null;
            if (Array.isArray(payload?.displays)) {
                for (let i = 0; i < payload.displays.length; i++) {
                    const display = payload.displays[i];
                    const itemSource = Array.isArray(source) ? source[i] : null;
                    const itemDiff = Array.isArray(extraMeta?.diffs) ? extraMeta.diffs[i] : null;
                    const row = Array.isArray(result.targets) ? result.targets[i] : null;
                    const connector = row?.connector || display?.connector;
                    const sha = row?.sha256 || itemSource?.data?.review?.sha256 || itemSource?.edidSha256 || null;
                    if (!connector) continue;
                    const meta = buildArtifactMeta(display, itemSource, itemDiff, customLabel);
                    if (result.trial_id) mergeArtifact(`${result.trial_id}:${connector}`, meta);
                    if (sha) mergeArtifact(`${connector}:${sha}`, meta);
                }
                return;
            }
            if (!payload?.trial_id) {
                const meta = buildArtifactMeta(payload, source, extraMeta?.diff || null, customLabel);
                if (result.trial_id) mergeArtifact(result.trial_id, meta);
                const connector = result.connector || payload?.connector;
                const sha = result.sha256 || extraMeta?.edidSha256 || source?.data?.review?.sha256 || source?.edidSha256 || null;
                if (connector && sha) {
                    mergeArtifact(`${connector}:${sha}`, meta);
                }
            }
        }

        function recordSettledProbe(trial) {
            const recordFn = window.EDIDWIZ?.probeLog?.record;
            if (typeof recordFn !== "function" || !finishedSignalStates.has(trial?.state)) return;
            for (const item of targets(trial)) {
                if (!item?.connector) continue;
                const dedupeKey = `${trial.trial_id}:${item.connector}:${trial.state}`;
                if (recordedProbeKeys.has(dedupeKey)) continue;
                rememberRecordedProbeKey(dedupeKey, trial.trial_id);
                const sig = item.signal_after || null;
                const artifact = trialArtifacts.get(`${trial.trial_id}:${item.connector}`) ||
                    trialArtifacts.get(trial.trial_id) ||
                    (item.sha256 ? trialArtifacts.get(`${item.connector}:${item.sha256}`) : null) ||
                    null;
                try {
                    recordFn({
                        trial_id: trial.targets ? `${trial.trial_id}:${item.connector}` : trial.trial_id,
                        label: artifact?.label || displayLabel(item.connector),
                        connector: item.connector,
                        state: trial.state,
                        signal_summary: sig?.summary || null,
                        link_summary: summarizeLink(sig),
                        dsc: typeof sig?.dsc_active === "boolean" ? sig.dsc_active : null,
                        edid_hex: artifact?.edid_hex || null,
                        original_hex: artifact?.original_hex || null,
                        diff_summary: artifact?.diff_summary || (item.sha256 ? `SHA-256 ${item.sha256.slice(0, 12)}` : null),
                        timestamp: new Date().toISOString(),
                        mode_switch: Boolean(item.mode_switch?.applied),
                    });
                    trialArtifacts.delete(`${trial.trial_id}:${item.connector}`);
                    if (!trial.targets) trialArtifacts.delete(trial.trial_id);
                    if (item.sha256) {
                        const sharedByActive = recent.some(t =>
                            t.trial_id !== trial.trial_id &&
                            running.has(t.state) &&
                            targets(t).some(row => row?.connector === item.connector && row?.sha256 === item.sha256)
                        );
                        if (!sharedByActive) trialArtifacts.delete(`${item.connector}:${item.sha256}`);
                    }
                } catch (_) { /* Best-effort probe log recording must not disrupt trial state. */ }
            }
        }

        function flushSettledWaiters(list) {
            for (const trial of list) {
                if (!finishedSignalStates.has(trial?.state)) continue;
                const waiters = settledWaiters.get(trial.trial_id);
                if (!waiters) continue;
                settledWaiters.delete(trial.trial_id);
                for (const entry of waiters) {
                    if (entry.timerId != null) clearTimeout(entry.timerId);
                    try { entry.resolve(trial); } catch (_) { /* Ignore waiter errors. */ }
                }
            }
        }

        function failSettledWaiters(errorMessage, filterIds = null) {
            const msg = errorMessage || "Trial status became unavailable.";
            for (const [trialId, waiters] of [...settledWaiters.entries()]) {
                if (filterIds && !filterIds.has(trialId)) continue;
                settledWaiters.delete(trialId);
                for (const entry of waiters) {
                    if (entry.timerId != null) clearTimeout(entry.timerId);
                    try { entry.resolve({trial_id: trialId, state: "failed", error: msg}); } catch (_) {}
                }
            }
        }

        function waitForTrialSettled(trialId, timeoutSeconds = 120) {
            const current = recent.find(t => t.trial_id === trialId);
            if (current && finishedSignalStates.has(current.state)) {
                return Promise.resolve(current);
            }
            return new Promise(resolve => {
                const list = settledWaiters.get(trialId) || [];
                const safetyMs = (Math.max(15, Number(timeoutSeconds) || 120) + 60) * 1000;
                const entry = {resolve, timerId: null};
                entry.timerId = window.setTimeout(() => {
                    const pendingList = settledWaiters.get(trialId);
                    if (pendingList) {
                        const next = pendingList.filter(item => item !== entry);
                        if (next.length) settledWaiters.set(trialId, next);
                        else settledWaiters.delete(trialId);
                    }
                    try {
                        resolve({
                            trial_id: trialId,
                            state: "failed",
                            error: "Timed out waiting for display trial settlement.",
                        });
                    } catch (_) {}
                }, safetyMs);
                list.push(entry);
                settledWaiters.set(trialId, list);
            });
        }

        function unmountPatterns(targetBody) {
            if (!targetBody) return;
            try {
                window.EDIDWIZ?.testPatterns?.unmount?.(targetBody);
            } catch (_) { /* Best-effort test pattern cleanup. */ }
        }

        function unmountAllPatterns() {
            for (const card of cards.values()) {
                if (card.visualChecks) card.visualChecks.open = false;
                if (card.visualBody) unmountPatterns(card.visualBody);
            }
        }

        function stopSignalPolling() {
            clearTimeout(signalPollTimer);
            signalPollTimer = null;
        }

        function trialSignalFingerprint(trial) {
            if (!trial) return "";
            return JSON.stringify(targets(trial).map(item => [item?.connector || "", item?.signal_after ?? null]));
        }

        function canAutoPollSignal(trial) {
            if (!awaitingDecision(trial)) return false;
            if (trial.signal_refresh_supported === false) return false;
            if (Number(trial.seconds_remaining) <= 3) return false;
            return true;
        }

        function setSignalStatus(card, text, isError = false) {
            if (!card?.signalStatus) return;
            card.signalStatus.textContent = text || "";
            card.signalStatus.classList.toggle("workspace-warning", Boolean(isError && text));
            card.signalStatus.hidden = !text;
        }

        function preserveFresherSignals(incoming, existing) {
            if (!existing || incoming.state !== "pending" || existing.state !== "pending") return incoming;
            if (Array.isArray(incoming.targets) && Array.isArray(existing.targets) &&
                incoming.targets.length === existing.targets.length) {
                const mergedTargets = incoming.targets.map((row, i) => {
                    const prev = existing.targets[i];
                    if (prev && prev.connector === row.connector && prev.signal_after) {
                        return {
                            ...row,
                            signal_before: prev.signal_before ?? row.signal_before,
                            signal_after: prev.signal_after,
                            signal_diff: prev.signal_diff ?? row.signal_diff,
                        };
                    }
                    return row;
                });
                return {
                    ...incoming,
                    targets: mergedTargets,
                    signal_refresh_supported: existing.signal_refresh_supported ?? incoming.signal_refresh_supported,
                };
            }
            if (!incoming.targets && !existing.targets && existing.signal_after) {
                return {
                    ...incoming,
                    signal_before: existing.signal_before ?? incoming.signal_before,
                    signal_after: existing.signal_after,
                    signal_diff: existing.signal_diff ?? incoming.signal_diff,
                    signal_refresh_supported: existing.signal_refresh_supported ?? incoming.signal_refresh_supported,
                };
            }
            return incoming;
        }

        function scheduleSignalPolling() {
            if (action || unknown || serverStopped || pollHalted || document.hidden || !panel.open) {
                stopSignalPolling();
                return;
            }
            const pendingTrial = recent.find(t => canAutoPollSignal(t));
            if (!pendingTrial) {
                signalPollTrialId = null;
                signalPollBackoffIndex = 0;
                stopSignalPolling();
                return;
            }
            if (signalPollTrialId !== pendingTrial.trial_id) {
                signalPollTrialId = pendingTrial.trial_id;
                signalPollBackoffIndex = 0;
            }
            if (signalPollTimer !== null || signalRefreshInFlight.has(pendingTrial.trial_id)) return;
            const targetId = pendingTrial.trial_id;
            const delay = SIGNAL_POLL_DELAYS[Math.min(signalPollBackoffIndex, SIGNAL_POLL_DELAYS.length - 1)];
            signalPollTimer = window.setTimeout(() => {
                signalPollTimer = null;
                if (action || unknown || serverStopped || pollHalted || document.hidden || !panel.open) return;
                const cur = recent.find(t => t.trial_id === targetId);
                if (!canAutoPollSignal(cur)) return;
                refreshTrialSignal(targetId, {manual: false});
            }, delay);
        }

        async function refreshTrialSignal(id, {manual = false} = {}) {
            if (action || unknown || serverStopped || signalRefreshInFlight.has(id)) return;
            const trial = recent.find(t => t.trial_id === id);
            if (!trial || trial.state !== "pending") return;
            if (manual) {
                stopSignalPolling();
                signalPollBackoffIndex = 0;
            }
            const order = generation;
            const beforeFp = trialSignalFingerprint(trial);
            signalRefreshInFlight.add(id);
            if (manual) manualSignalRefreshInFlight.add(id);
            const startCard = cards.get(id);
            if (startCard?.refreshSignalBtn) {
                startCard.refreshSignalBtn.disabled = true;
                if (manual) {
                    startCard.refreshSignalBtn.textContent = "Refreshing\u2026";
                    startCard.refreshSignalBtn.setAttribute("aria-busy", "true");
                    setSignalStatus(startCard, "Refreshing signal\u2026", false);
                }
            }
            try {
                const result = await post("/api/trial", {trial_id: id, decision: "refresh_signal"});
                if (order !== generation || serverStopped || action) return;
                if (!valid(result) || result.trial_id !== id) return;
                const existingIndex = recent.findIndex(t => t.trial_id === id);
                const existing = existingIndex >= 0 ? recent[existingIndex] : null;
                if (!existing || finishedSignalStates.has(existing.state) ||
                    (existing.state !== "pending" && result.state === "pending")) {
                    return;
                }
                const nextRecent = recent.slice();
                nextRecent[existingIndex] = result;
                recent = nextRecent;
                signalRefreshSeq++;
                latestRefreshSeqByTrial.set(id, signalRefreshSeq);
                const afterFp = trialSignalFingerprint(result);
                if (afterFp !== beforeFp) {
                    signalPollBackoffIndex = 0;
                } else if (!manual) {
                    signalPollBackoffIndex = Math.min(signalPollBackoffIndex + 1, SIGNAL_POLL_DELAYS.length - 1);
                }
                recordTrialStates(recent, false);
                render();
                if (manual) {
                    const card = cards.get(id);
                    if (finishedSignalStates.has(result.state)) {
                        setSignalStatus(card, "", false);
                    } else if (result.signal_refresh_supported === false) {
                        setSignalStatus(card, "Live signal refresh is unavailable for this trial.", true);
                    } else {
                        const hhmmss = new Date().toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"});
                        setSignalStatus(card, `Signal refreshed at ${hhmmss}.`, false);
                    }
                }
                if (finishedSignalStates.has(result.state)) {
                    stopSignalPolling();
                    await flushIdentityActions(order);
                    if (order !== generation || serverStopped) return;
                    flushSignalRefresh();
                    flushSettledWaiters(recent);
                }
                schedule();
            } catch (error) {
                if (!manual) {
                    signalPollBackoffIndex = Math.min(signalPollBackoffIndex + 1, SIGNAL_POLL_DELAYS.length - 1);
                } else if (order === generation && !serverStopped) {
                    const card = cards.get(id);
                    const reason = error?.message || "Could not refresh signal.";
                    setSignalStatus(card, `Signal refresh failed: ${reason}`, true);
                }
            } finally {
                signalRefreshInFlight.delete(id);
                if (manual) manualSignalRefreshInFlight.delete(id);
                const card = cards.get(id);
                if (card?.refreshSignalBtn) {
                    const cur = recent.find(t => t.trial_id === id);
                    const manualBusy = manualSignalRefreshInFlight.has(id);
                    card.refreshSignalBtn.disabled = action || unknown || !awaitingDecision(cur) || signalRefreshInFlight.has(id);
                    card.refreshSignalBtn.textContent = manualBusy ? "Refreshing\u2026" : "Refresh signal";
                    card.refreshSignalBtn.setAttribute("aria-busy", String(manualBusy));
                }
                if (!serverStopped) scheduleSignalPolling();
            }
        }

        function recordTrialStates(list, fromMutation = false) {
            const liveIds = new Set();
            for (const trial of list) {
                liveIds.add(trial.trial_id);
                const previous = trialStates.get(trial.trial_id);
                const transitioned = running.has(previous) || (fromMutation && previous === undefined);
                if (finishedSignalStates.has(trial.state) && transitioned) {
                    recordSettledProbe(trial);
                    signalRefreshPending = true;
                    for (const item of targets(trial)) {
                        if (item?.connector) finishedSignalConnectors.add(item.connector);
                    }
                    if (trial.state === "reverted") {
                        for (const item of targets(trial)) {
                            if (item?.connector) {
                                pendingIdentityActions.push({
                                    connector: item.connector,
                                    kind: "reverted",
                                    restoredSha: item.restored_edid_sha256 || trial.restored_edid_sha256 || "",
                                });
                            }
                        }
                    } else if (trial.state === "kept") {
                        for (const item of targets(trial)) {
                            if (item?.connector) {
                                pendingIdentityActions.push({connector: item.connector, kind: "kept", restoredSha: ""});
                            }
                        }
                    }
                }
                trialStates.set(trial.trial_id, trial.state);
            }
            for (const id of [...trialStates.keys()]) {
                if (!liveIds.has(id)) {
                    trialStates.delete(id);
                    latestRefreshSeqByTrial.delete(id);
                }
            }
            for (const [key, trialId] of [...recordedProbeKeys.entries()]) {
                if (!liveIds.has(trialId)) recordedProbeKeys.delete(key);
            }
        }

        function boundSignalConnector() {
            const current = snapshot();
            const connector = current?.origin?.connector || null;
            if (!connector) return null;
            if (readyForDevice()) return connector;
            const selected = byId("connector-select")?.value || null;
            return selected === connector && finishedSignalConnectors.has(connector) ? connector : null;
        }

        function flushSignalRefresh() {
            if (!signalRefreshPending || busy()) return;
            signalRefreshPending = false;
            const connector = boundSignalConnector();
            finishedSignalConnectors.clear();
            const refreshSignal = window.EDIDWIZ?.signal?.refresh;
            if (!connector || typeof refreshSignal !== "function") return;
            try {
                const pending = refreshSignal(connector);
                if (pending && typeof pending.catch === "function") pending.catch(() => {});
            } catch (_) { /* Best-effort signal refresh must never interfere with trial state. */ }
        }

        function busy() {
            return action || unknown || recent.some(trial => running.has(trial.state));
        }

        function currentTrialStatus() {
            const activeTrials = recent.filter(t => running.has(t.state));
            const activeConnectors = [...new Set(
                activeTrials.flatMap(t => targets(t).map(item => item?.connector).filter(Boolean))
            )];
            const pendingSignals = {};
            for (const trial of activeTrials) {
                if (trial.state !== "pending") continue;
                for (const item of targets(trial)) {
                    if (item?.connector && item.signal_after) {
                        pendingSignals[item.connector] = item.signal_after;
                    }
                }
            }
            // Derive currently-kept temporary overrides from the newest trial per connector.
            const latestByConnector = new Map();
            for (const trial of recent) {
                for (const item of targets(trial)) {
                    if (item?.connector && !latestByConnector.has(item.connector)) {
                        latestByConnector.set(item.connector, {state: trial.state, recovered: Boolean(item.recovery)});
                    }
                }
            }
            const keptConnectors = [...latestByConnector.entries()]
                .filter(([, info]) => info.state === "kept" && !info.recovered)
                .map(([connector]) => connector)
                .sort();
            return {
                busy: busy(),
                action,
                unknown,
                active: activeTrials.length > 0,
                active_connectors: activeConnectors,
                kept_connectors: keptConnectors,
                sync_error: lastSyncError,
                pending_signals: pendingSignals,
            };
        }

        function renderSyncError() {
            const show = unknown && Boolean(lastSyncError);
            syncErrorBox.hidden = !show;
            syncErrorText.textContent = show ? "Trial status unavailable: " + lastSyncError : "";
            syncRetryBtn.disabled = syncing || action || serverStopped;
        }

        function awaitingDecision(trial) {
            return trial?.state === "pending" && trial.pending_confirmation === true && trial.seconds_remaining > 0;
        }

        function shortcutTarget() {
            if (action || unknown) return null;
            const active = recent.filter(t => running.has(t.state));
            return active.length === 1 && awaitingDecision(active[0]) ? active[0] : null;
        }

        function undoWithKey(event) {
            if (event.key !== "F8" || !event.isTrusted || event.defaultPrevented || event.repeat || event.isComposing ||
                event.ctrlKey || event.metaKey || event.altKey || event.shiftKey || document.hidden || !document.hasFocus()) return;
            const target = shortcutTarget();
            if (!target) return;
            event.preventDefault();
            run(() => decide(target.trial_id, "undo", "F8"));
            open();
        }

        function open() {
            if (!panel.open) {
                panel.showModal();
                close.focus();
            }
            signalPollBackoffIndex = 0;
            scheduleSignalPolling();
        }

        function targets(trial) {
            return trial.targets ?? [trial];
        }

        function valid(item) {
            if (!item || typeof item.trial_id !== "string" || !item.trial_id ||
                !(item.state === "pending" || Object.hasOwn(messages, item.state))) return false;
            if (item.targets === undefined) return typeof item.connector === "string" && !!item.connector;
            return Array.isArray(item.targets) && item.targets.length >= 2 && !("connector" in item) &&
                item.targets.every(t => typeof t?.connector === "string" && t.connector && /^[a-f0-9]{64}$/.test(t.sha256)) &&
                new Set(item.targets.map(t => t.connector)).size === item.targets.length;
        }

        async function recoverTarget(id, item, operation, {continueToInstall = false} = {}) {
            if (busy() || !panel.open) return;
            const route = "/api/trial/recovery";
            const payload = {trial_id: id, connector: item.connector, action: operation};
            const correct = row => row?.trial_id === id && row.connector === item.connector && row.action === operation;
            const bypass = operation === "bypass";
            const label = displayLabel(item.connector);
            generation++;
            action = true;
            clearObservations();
            render();
            let submitted = false;
            let cancelled = false;
            let recoveryVerified = false;
            try {
                const plan = await post(route, {...payload, dry_run: true});
                if (!panel.open) return;
                const returned = !bypass && (plan?.verify_returned === true ||
                    (Boolean(plan?.restore_edid_sha256) &&
                        plan?.override_sha256 === plan?.restore_override_sha256 &&
                        plan?.edid_sha256 === plan?.restore_edid_sha256));
                if (!correct(plan) || plan.dry_run !== true || !plan.review_sha256) {
                    throw new Error("The recovery preview does not match this display and trial.");
                }
                const content = ui.node("div");
                if (bypass) {
                    content.append(ui.node("p", plan.snapshot_ready ?
                        "Save a separate backup, clear the live override and request one mode scan." :
                        "Only an offline capture is possible. The display identity will remain unverified.",
                        plan.snapshot_ready ? "" : "workspace-warning"));
                } else {
                    if (returned) content.append(ui.node("p",
                        "Both saved values are present. Verify them again without writing the override slot. " +
                        (plan.override_sha256 && plan.override_sha256 !== plan.edid_sha256 ?
                            "The staged override will stay inactive." : "This requests a new mode scan.")));
                    if (!plan.restore_override_sha256) {
                        content.append(ui.node("p", "Restore an empty override slot."));
                    }
                }
                const detailEntries = [
                    ["Trial backup", plan.backup_path || item.backup_path, true],
                    ["Current override SHA-256", plan.override_sha256 || "empty", Boolean(plan.override_sha256)],
                    ["Reported EDID SHA-256", plan.edid_sha256 || "unavailable", Boolean(plan.edid_sha256)],
                ];
                if (!bypass) {
                    detailEntries.push(
                        ["Restore reported EDID SHA-256", plan.restore_edid_sha256, Boolean(plan.restore_edid_sha256)],
                        ["Restore previous override SHA-256", plan.restore_override_sha256 || "empty", Boolean(plan.restore_override_sha256)],
                    );
                }
                content.append(techDetails(detailEntries));
                const choice = await ui.dialog({
                    title: (bypass ? "Bypass the live override on " : "Restore the previous settings on ") + label + "?",
                    message: "Only this connector will change. Startup settings stay in place. The display may go blank. " +
                        (bypass ? "The saved override will not be reapplied automatically." :
                            "Restoring the saved state can rescan modes. Check the picture afterwards."),
                    content, actions: [{label: "Cancel", value: null},
                        {label: bypass ? "Bypass and rescan" : returned ? "Verify previous settings" : "Restore previous settings",
                            id: "confirm-trial-recovery", value: "confirm", danger: true}],
                });
                if (choice !== "confirm" || !panel.open) return;
                submitted = true;
                const result = await post(route, {...payload, confirm: true, review_sha256: plan.review_sha256});
                if (!correct(result) || result.dry_run !== false || result.recovery_verified !== true || !result.backup_path) {
                    throw new Error("The server did not verify the requested recovery.");
                }
                recoveryVerified = true;
            } catch (error) {
                if (isPolkitCancelled(error)) {
                    cancelled = true;
                    showPolkitCancelled();
                    return;
                }
                if (submitted) error.message += " Check the picture and current state before making another change.";
                if (error.data?.backup_path || error.data?.needs_sudo) {
                    const cli = api.workspace?.adminCli?.() ||
                        document.querySelector('meta[name="admin-cli"]')?.content || "edid-wizard";
                    const ctx = {
                        action: bypass ? "bypass" : "restore",
                        connector: item.connector,
                        backup_path: item.backup_path,
                        command: bypass
                            ? `sudo ${cli} clear-override ${item.connector} --rescan --dry-run`
                            : (item.recovery_preview_command || `sudo ${cli} restore-override ${item.backup_path} --dry-run`),
                        allowExport: false,
                    };
                    if (typeof api.workspace?.reportError === "function") {
                        api.workspace.reportError(error, ctx);
                        return;
                    }
                    throw error;
                }
                await ui.dialog({title: submitted ? "Recovery unverified" : "Review unavailable",
                    message: error.message, error: true});
            } finally {
                action = false;
                if (submitted && !cancelled) {
                    invalidate();
                    if (recoveryVerified) {
                        api.workspace?.clearIdentity?.(item.connector);
                    }
                    signalRefreshPending = true;
                    finishedSignalConnectors.add(item.connector);
                    unknown = true;
                    await synchronize(false);
                    if (recoveryVerified && !bypass && !unknown && !serverStopped) {
                        await rebindCurrentSafe(item.connector);
                    }
                }
                render();
                flushSignalRefresh();
            }
            if (continueToInstall && recoveryVerified && !bypass && !cancelled) {
                if (panel.open) panel.close();
                api.workspace?.openInstallReview?.();
            }
        }

        function describe(trial) {
            const content = document.createDocumentFragment();
            const recover = ["kept", "rollback_failed"].includes(trial.state);
            const showSignal = signalStates.has(trial.state);
            if (recover && targets(trial).some(t => !t.recovery && t.recovery_preview_command)) {
                content.append(ui.node("p", "Review a recovery here or use the terminal fallback below. " +
                    "The preview checks the backup and current override without changing the display."));
            }
            for (const item of targets(trial)) {
                if (trial.targets) content.append(ui.node("h4", displayLabel(item.connector)));
                if (showSignal && hasSignalData(item)) {
                    const slot = ui.node("div", null, "trial-signal-slot");
                    if (item.connector) slot.dataset.connector = item.connector;
                    try {
                        window.EDIDWIZ?.signal?.renderTrialDiff?.(
                            slot,
                            item.signal_before || null,
                            item.signal_after || null,
                            item.signal_diff || null,
                        );
                    } catch (_) { /* Never break trial card rendering on signal diff errors. */ }
                    content.append(slot);
                }
                if (item.mode_switch && typeof item.mode_switch === "object") {
                    const modeInfo = describeModeSwitch(item.mode_switch, trial.state);
                    if (modeInfo.text) {
                        const modeClass = modeInfo.severity === "error"
                            ? "trial-mode-switch is-error workspace-warning"
                            : modeInfo.severity === "warning"
                                ? "trial-mode-switch is-warning workspace-warning"
                                : "trial-mode-switch";
                        const modeLine = ui.node("p", modeInfo.text, modeClass);
                        if (modeInfo.severity === "error") modeLine.setAttribute("role", "alert");
                        content.append(modeLine);
                    }
                }
                if (item.backup_path && trial.state === "kept") {
                    content.append(backupPathRow("Recorded backup", item.backup_path));
                }
                if (item.emergency_baseline_replayed === true || (trial.emergency_baseline_replayed === true && !trial.targets)) {
                    const cli = api.workspace?.adminCli?.() ||
                        document.querySelector('meta[name="admin-cli"]')?.content || "edid-wizard";
                    content.append(ui.node(
                        "p",
                        `Baseline EDID remains in the override slot on ${displayLabel(item.connector)} because clearing returned zero bytes. ` +
                        "After DDC recovers and before installing permanently, clear the override using the terminal fallback below.",
                        "workspace-warning",
                    ));
                    content.append(techDetails([
                        ["Terminal fallback", `sudo ${cli} clear-override ${item.connector} --dry-run`, true],
                    ]));
                }
                if (item.recovery) {
                    const bypassed = item.recovery.action === "bypass";
                    content.append(ui.node("p", (bypassed ? "Live override bypassed" : "Previous settings restored") +
                        " on " + displayLabel(item.connector) + ". Check the picture."));
                    if (bypassed && item.recovery.backup_path) {
                        content.append(backupPathRow("Bypass backup", item.recovery.backup_path));
                    }
                } else if (recover && item.recovery_preview_command) {
                    const controls = ui.node("div", null, "modal-footer");
                    if (trial.state === "kept" && !trial.targets) {
                        const continueBtn = ui.button(
                            "Restore and continue to install",
                            () => run(() => recoverTarget(trial.trial_id, item, "restore", {continueToInstall: true})),
                            "mod-btn mod-btn-primary",
                        );
                        continueBtn.setAttribute("aria-label", "Restore and continue to install for " + item.connector);
                        controls.append(continueBtn);
                    }
                    for (const operation of ["restore", "bypass"]) {
                        const label = operation === "bypass" ? "Review bypass" : "Review restore";
                        const btn = ui.button(label, () => run(() => recoverTarget(trial.trial_id, item, operation)));
                        btn.setAttribute("aria-label", label + " for " + item.connector);
                        controls.append(btn);
                    }
                    content.append(controls);
                } else if (recover && !item.backup_path) {
                    content.append(ui.node("p", "No recovery backup was recorded for this display.", "workspace-warning"));
                }
                const techEntries = [
                    ["EDID SHA-256", item.sha256, true],
                ];
                if (item.backup_path && trial.state !== "kept") {
                    techEntries.push(["Recorded backup", item.backup_path, true]);
                }
                const hasRecoveryCmd = Boolean(recover && !item.recovery && item.recovery_preview_command);
                if (hasRecoveryCmd) {
                    techEntries.push(["Terminal fallback", item.recovery_preview_command, true, "workspace-command"]);
                }
                content.append(techDetails(techEntries, undefined, hasRecoveryCmd));
            }
            return content;
        }

        const comparisons = {
            active: "Both the reported EDID and the staged override matched this trial. Check the picture separately.",
            staged: "The staged override matched this trial. Linux reported a different EDID.",
            conflict: "Linux reported this trial’s EDID, but the staged override was missing or different.",
            different: "Both the reported EDID and the staged override differed from this trial.",
            absent: "No override was staged. Linux reported a different EDID.",
            disconnected: "The display was disconnected.",
            connection_unknown: "Linux could not determine whether the display was connected.",
            unavailable: "Could not verify the EDID and override. Check the connection and read permissions.",
        };

        function comparison(row, target) {
            if (!row || row.connector !== target.connector || row.sha256 !== target.sha256 ||
                !Object.hasOwn(comparisons, row.activation) || !/^[a-f0-9]{64}$/.test(target.sha256) ||
                (row.activation === "active" && (row.connected !== true || row.activation_issue ||
                    row.edid_sha256 !== target.sha256 || row.override_sha256 !== target.sha256))) {
                throw new Error("The display check did not match this trial.");
            }
            const noConnection = ["disconnected", "connection_unknown"].includes(row.activation);
            let text = comparisons[row.activation];
            if (row.activation_issue) text = noConnection ? text + " " + row.activation_issue : row.activation_issue;
            if (noConnection || (row.activation === "unavailable" && row.connected !== null)) {
                text += row.override_sha256 === null ? " No override was staged." : row.override_sha256 === target.sha256
                    ? " The staged override matched this trial." : " A different override was staged.";
            }
            return ui.node("p", row.connector + " — " + text, row.activation === "active" ? "" : "workspace-warning");
        }

        function clearObservations() {
            for (const card of cards.values()) {
                card.current.replaceChildren();
                card.observedState = null;
                card.observe.disabled = false;
            }
        }

        async function observe(id) {
            const trial = recent.find(t => t.trial_id === id);
            const card = cards.get(id);
            if (!trial || !card || busy() || card.observe.disabled) return;
            const result = ui.node("div", "Reading the reported EDID and staged override…");
            card.current.replaceChildren(result);
            card.observe.disabled = true;
            try {
                const data = await post("/api/trial", {trial_id: id, decision: "observe"});
                if (!result.isConnected) return;
                const expected = targets(trial);
                if (data?.trial_id !== id || !Array.isArray(data.observations) || data.observations.length !== expected.length) {
                    throw new Error("The display check did not cover this trial.");
                }
                const hhmm = new Date().toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
                card.observedState = trial.state;
                result.replaceChildren(
                    ui.node("p", `Checked at ${hhmm} — click again to refresh`),
                    ...data.observations.map((row, i) => comparison(row, expected[i])),
                );
            } catch (error) {
                card.observedState = trial.state;
                result.textContent = "Current state unavailable. " + error.message;
            } finally {
                if (result.isConnected) card.observe.disabled = false;
            }
        }

        function cardFor(id) {
            if (cards.has(id)) return cards.get(id);
            const container = ui.node("section", null, "trial-card");
            const name = ui.node("h3");
            const state = ui.node("p");
            state.setAttribute("role", "status");
            const details = ui.node("div");
            const controls = ui.node("div", null, "modal-footer");
            const undo = ui.button("Undo now", () => run(() => decide(id, "undo")));
            const keep = ui.button("Keep", () => run(() => decide(id, "keep")), "mod-btn mod-btn-primary");
            const refreshSignalBtn = ui.button("Refresh signal", () => { refreshTrialSignal(id, {manual: true}); }, "mod-btn mod-btn-secondary");
            undo.dataset.decision = "undo";
            keep.dataset.decision = "keep";
            refreshSignalBtn.dataset.decision = "refresh_signal";
            controls.append(undo, keep, refreshSignalBtn);
            const signalStatus = ui.node("p", "", "trial-signal-status guided-hint");
            signalStatus.setAttribute("aria-live", "polite");
            signalStatus.setAttribute("aria-atomic", "true");
            signalStatus.hidden = true;
            const visualChecks = ui.node("details", null, "trial-visual-checks");
            const visualSummary = ui.node("summary", "Visual checks (chroma 4:4:4, motion/flicker, 8-bit banding check)");
            const visualBody = ui.node("div", null, "trial-visual-checks-body");
            visualChecks.append(visualSummary, visualBody);
            visualChecks.addEventListener("toggle", () => {
                const cur = recent.find(t => t.trial_id === id);
                if (visualChecks.open && awaitingDecision(cur) && !unknown && panel.open) {
                    try {
                        window.EDIDWIZ?.testPatterns?.mount?.(visualBody);
                    } catch (_) { /* Never break trial card on pattern mount failure. */ }
                } else {
                    unmountPatterns(visualBody);
                }
            });
            const check = ui.button("Check current state", () => run(() => observe(id)));
            const current = ui.node("div");
            current.setAttribute("aria-live", "polite");
            container.append(name, state, controls, signalStatus, details, visualChecks, check, current);
            const card = {
                container, name, state, details, controls, keep, undo, refreshSignalBtn, signalStatus,
                visualChecks, visualBody, observe: check, current, finishedHeader: "",
            };
            cards.set(id, card);
            return card;
        }

        function render() {
            renderSyncError();
            const checkingDisabled = busy();
            const ids = new Set(recent.map(t => t.trial_id));
            for (const [id, card] of cards) {
                if (!ids.has(id)) {
                    if (card.visualChecks) card.visualChecks.open = false;
                    unmountPatterns(card.visualBody);
                    card.container.remove();
                    cards.delete(id);
                }
            }
            const shortcut = shortcutTarget();
            const polkitAvailable = Boolean(api.workspace?.getCapabilities?.()?.polkit_available);
            let assignedRefreshBtnId = false;
            let assignedVisualChecksId = false;
            for (const trial of [...recent].reverse()) {
                const card = cardFor(trial.trial_id);
                if (card.observedState && card.observedState !== trial.state) {
                    card.current.replaceChildren();
                    card.observedState = null;
                }
                if (!card.container.isConnected) {
                    if (syncErrorBox.isConnected) syncErrorBox.after(card.container);
                    else body.prepend(card.container);
                }
                const pending = awaitingDecision(trial);
                const modeSwitchPending = trial.mode_switch_pending === true;
                const keepBlocked = !trial.apply_verified || modeSwitchPending;
                const name = trial.targets ? `all ${trial.targets.length} displays` : displayLabel(trial.connector);
                const check = trial.targets ? "Check every picture." : "Check the picture.";
                const modeHint = modeSwitchPending
                    ? " Switching display mode\u2026 Keep becomes available once the switch finishes."
                    : (!trial.apply_verified ? " Waiting for display verification before Keep is enabled." : "");
                const prompt = `${check} ${trial.seconds_remaining} seconds remain.${modeHint} ` +
                    "Leaving the countdown to expire automatically reverts to the previous settings. " +
                    "Keep the server running until finished. Closing this window does not keep the change." +
                    (trial === shortcut ? " Press F8 in this tab to undo." : "");
                if (trial === shortcut) card.undo.setAttribute("aria-keyshortcuts", "F8");
                else card.undo.removeAttribute("aria-keyshortcuts");
                card.name.textContent = trial.targets ? "Group trial for " + name : name;
                const recovered = targets(trial).every(item => item.recovery);
                const revertReasonText = trial.state === "reverted" && trial.revert_reason
                    ? (revertReasons[trial.revert_reason] || ("Reason: " + String(trial.revert_reason)))
                    : "";
                const rollbackNote = ["failed", "rollback_failed"].includes(trial.state) && typeof trial.rolled_back === "boolean"
                    ? (trial.rolled_back
                        ? "Previous override settings were restored."
                        : "Rollback was not confirmed. Check the display state before retrying.")
                    : "";
                const statusMessage = unknown
                    ? (lastSyncError
                        ? "Status unavailable: " + lastSyncError
                        : "Status unavailable. Waiting for server confirmation.")
                    : pending
                        ? prompt
                        : recovered
                            ? "Recovery verified. Check the picture."
                            : [messages[trial.state] || "Checking the outcome…", revertReasonText, rollbackNote, trial.error]
                                .filter(Boolean).join(" ");
                card.state.textContent = statusMessage;
                card.state.classList.toggle("workspace-warning", !recovered && ["failed", "rollback_failed"].includes(trial.state));
                card.observe.hidden = checkingDisabled;
                const hasSignalRenderer = typeof window.EDIDWIZ?.signal?.renderTrialDiff === "function";
                const isFinished = finishedSignalStates.has(trial.state);
                const finishedHeader = isFinished
                    ? `${trial.state}|${polkitAvailable ? 1 : 0}|${hasSignalRenderer ? 1 : 0}|` +
                      targets(trial).map(t =>
                          `${t.recovery ? `${t.recovery.action}:${t.recovery.backup_path || ""}` : ""}:` +
                          `${t.mode_switch ? `${t.mode_switch.status || ""}:${t.mode_switch.revert_ok ?? ""}:${t.mode_switch.reverted ?? ""}` : ""}`
                      ).join(",")
                    : "";
                if (!isFinished || card.finishedHeader !== finishedHeader) {
                    const key = JSON.stringify([trial.state, trial.revert_reason ?? null, polkitAvailable,
                        trial.emergency_baseline_replayed ?? false, hasSignalRenderer, trial.targets ??
                        [trial.sha256, trial.backup_path, trial.recovery_preview_command, trial.recovery,
                            trial.emergency_baseline_replayed ?? false, trial.mode_switch ?? null,
                            trial.signal_before ?? null, trial.signal_after ?? null, trial.signal_diff ?? null]]);
                    if (card.key !== key) {
                        card.key = key;
                        card.details.replaceChildren(describe(trial));
                    }
                    card.finishedHeader = finishedHeader;
                }
                for (const button of card.details.querySelectorAll("button")) button.disabled = checkingDisabled;
                card.keep.textContent = trial.targets ? "Keep all" : "Keep";
                card.undo.textContent = trial.targets ? "Undo all" : "Undo now";
                card.controls.hidden = !pending;
                card.undo.disabled = action || unknown || !pending;
                card.keep.disabled = card.undo.disabled || keepBlocked;
                if (pending && modeSwitchPending) {
                    card.keep.title = "Switching display mode\u2026";
                } else if (pending && !trial.apply_verified) {
                    card.keep.title = "Waiting for display verification\u2026";
                } else {
                    card.keep.removeAttribute("title");
                }
                const refreshing = signalRefreshInFlight.has(trial.trial_id);
                const manualRefreshing = manualSignalRefreshInFlight.has(trial.trial_id);
                card.refreshSignalBtn.disabled = action || unknown || !pending || refreshing;
                card.refreshSignalBtn.textContent = manualRefreshing ? "Refreshing\u2026" : "Refresh signal";
                card.refreshSignalBtn.setAttribute("aria-busy", String(manualRefreshing));
                if (!pending) setSignalStatus(card, "", false);
                if (pending && !assignedRefreshBtnId) {
                    card.refreshSignalBtn.id = "trial-refresh-signal-btn";
                    assignedRefreshBtnId = true;
                } else if (card.refreshSignalBtn.id === "trial-refresh-signal-btn") {
                    card.refreshSignalBtn.removeAttribute("id");
                }
                const showVisualChecks = pending && !unknown;
                card.visualChecks.hidden = !showVisualChecks;
                if (showVisualChecks && !assignedVisualChecksId) {
                    card.visualChecks.id = "trial-visual-checks";
                    assignedVisualChecksId = true;
                } else if (card.visualChecks.id === "trial-visual-checks") {
                    card.visualChecks.removeAttribute("id");
                }
                if (!showVisualChecks && (card.visualChecks.open || card.visualBody.childElementCount)) {
                    card.visualChecks.open = false;
                    unmountPatterns(card.visualBody);
                }
                card.keep.setAttribute("aria-label", "Keep " + name);
                card.undo.setAttribute("aria-label", "Undo " + name);
                card.refreshSignalBtn.setAttribute("aria-label", "Refresh signal for " + name);
            }
            statusButton.hidden = !recent.length && !unknown;
            statusButton.textContent = unknown ? "Recheck trials" : recent.some(t => running.has(t.state))
                ? "Display trial active" : "Trial history";
            updateControls();
            const detail = currentTrialStatus();
            const stateKey = JSON.stringify(detail);
            if (stateKey !== displayedStateKey) {
                displayedStateKey = stateKey;
                document.dispatchEvent(new CustomEvent("edid-trial-change", {detail}));
            }
        }

        function schedule() {
            clearTimeout(timer);
            if (action || serverStopped || pollHalted) {
                stopSignalPolling();
                if (pollHalted && settledWaiters.size > 0) {
                    failSettledWaiters(lastSyncError || "Trial polling halted.");
                }
                return;
            }
            if (unknown) {
                stopSignalPolling();
                if (retryAttempts < 5) {
                    const delay = Math.min(30000, 1500 * (2 ** retryAttempts));
                    retryAttempts++;
                    timer = window.setTimeout(() => run(() => synchronize(false)), delay);
                } else if (settledWaiters.size > 0) {
                    failSettledWaiters(lastSyncError || "Lost connection to the EDID Wizard server.");
                }
                return;
            }
            if (recent.some(t => running.has(t.state))) {
                timer = window.setTimeout(() => run(() => synchronize(false)), 900);
            }
            scheduleSignalPolling();
        }

        async function synchronize(show = false) {
            if ((syncing && activeSyncGen === generation) || action || serverStopped) return;
            const mySync = ++syncSeq;
            syncing = true;
            activeSyncGen = generation;
            renderSyncError();
            const order = generation;
            const syncStartRefreshSeq = signalRefreshSeq;
            try {
                const result = await request("/api/trials");
                if (order !== generation || serverStopped) return;
                if (!Array.isArray(result.trials) || !result.trials.every(valid)) {
                    throw new Error("Could not verify the state of the last display trial.");
                }
                const prevById = new Map(recent.map(t => [t.trial_id, t]));
                recent = result.trials.map(incoming => {
                    const refreshedSeq = latestRefreshSeqByTrial.get(incoming.trial_id) || 0;
                    if (refreshedSeq > syncStartRefreshSeq) {
                        return preserveFresherSignals(incoming, prevById.get(incoming.trial_id));
                    }
                    return incoming;
                });
                unknown = false;
                lastSyncError = "";
                lastAnnouncedError = "";
                pollHalted = false;
                retryAttempts = 0;
                recordTrialStates(recent, false);
                render();
                await flushIdentityActions(order);
                if (order !== generation || serverStopped) return;
                flushSignalRefresh();
                flushSettledWaiters(recent);
                if (settledWaiters.size > 0) {
                    const presentIds = new Set(recent.map(t => t.trial_id));
                    const missingIds = new Set([...settledWaiters.keys()].filter(id => !presentIds.has(id)));
                    if (missingIds.size > 0) {
                        failSettledWaiters("Trial is no longer tracked by the server.", missingIds);
                    }
                }
                if (show && recent.length) open();
            } catch (error) {
                if (order === generation && !serverStopped) {
                    unknown = true;
                    stopSignalPolling();
                    unmountAllPatterns();
                    const msg = error?.message || "Could not check trial status.";
                    lastSyncError = msg;
                    if (error?.status === 401 || error?.status === 403) {
                        pollHalted = true;
                        clearTimeout(timer);
                        failSettledWaiters(msg);
                    }
                    render();
                    if (msg !== lastAnnouncedError) {
                        lastAnnouncedError = msg;
                        notify(msg, "error");
                    }
                }
            } finally {
                if (syncSeq === mySync) {
                    syncing = false;
                    activeSyncGen = -1;
                }
                renderSyncError();
                if (!serverStopped && syncSeq === mySync) schedule();
            }
        }

        function accept(trial) {
            if (!valid(trial)) throw new Error("Missing trial identity. Check the last trial on the server.");
            recent = [trial, ...recent.filter(t => t.trial_id !== trial.trial_id)];
            unknown = false;
            lastSyncError = "";
            retryAttempts = 0;
            recordTrialStates(recent, true);
            render();
        }

        function matches(result, payload, source) {
            if (!valid(result)) return false;
            if (payload.trial_id) {
                const previous = recent.find(t => t.trial_id === payload.trial_id);
                if (!previous || payload.trial_id !== result.trial_id) return false;
                const before = targets(previous);
                return before.length === targets(result).length && targets(result).every((t, i) =>
                    t.connector === before[i].connector && t.sha256 === before[i].sha256);
            }
            if (!payload.displays) {
                const expectedSha = source?.data?.review?.sha256 || source?.edidSha256 || source?.sha256 || "";
                return result.connector === payload.connector &&
                    (expectedSha ? result.sha256 === expectedSha : /^[a-f0-9]{64}$/.test(result.sha256));
            }
            return result.targets?.length === payload.displays.length && result.targets.every((t, i) =>
                t.connector === payload.displays[i].connector && t.sha256 === source[i].data.review.sha256);
        }

        async function mutation(route, payload, source = null, extraMeta = null) {
            if (action) return null;
            generation++;
            action = true;
            clearTimeout(timer);
            stopSignalPolling();
            clearObservations();
            capturePreWriteArtifacts(payload, source, extraMeta);
            render();
            let lost = false;
            let cancelled = false;
            let preOpRefusal = false;
            let staleBinding = false;
            try {
                const result = await post(route, payload);
                if (!matches(result, payload, source)) {
                    throw new Error("The trial response does not match the requested display.");
                }
                captureTrialArtifacts(result, payload, source, extraMeta);
                accept(result);
                if (!payload.trial_id) open();
                return result;
            } catch (error) {
                const isStartRoute = route === "/api/write" || route === "/api/write-group";
                const definitivePreOp = isStartRoute &&
                    !error?.data?.trial_id &&
                    error?.data?.rollback_failed !== true &&
                    !error?.data?.backup_path &&
                    (error?.data?.needs_sudo === true ||
                        error?.data?.code === "kernel_lockdown" ||
                        error?.data?.code === "permission_denied" ||
                        error?.data?.code === "invalid_request" ||
                        [400, 401, 403, 409].includes(error?.status));
                if (isPolkitCancelled(error)) {
                    cancelled = true;
                } else if (matches(error.data, payload, source)) {
                    captureTrialArtifacts(error.data, payload, source, extraMeta);
                    accept(error.data);
                    open();
                } else if (definitivePreOp) {
                    preOpRefusal = true;
                    staleBinding = error?.status === 409 && /changed|read and review/i.test(error?.message || "");
                } else {
                    lost = true;
                    unknown = true;
                    unmountAllPatterns();
                }
                throw error;
            } finally {
                action = false;
                if (staleBinding || (!cancelled && !preOpRefusal && (payload.displays || sameOrigin(snapshot()?.origin, source?.origin)))) {
                    invalidate();
                }
                render();
                await flushIdentityActions();
                flushSignalRefresh();
                flushSettledWaiters(recent);
                if (lost) await synchronize(true);
                else schedule();
            }
        }

        async function decide(id, decision, shortcut) {
            const trial = recent.find(item => item.trial_id === id);
            if (action || unknown || !awaitingDecision(trial) ||
                (decision === "keep" && (!trial.apply_verified || trial.mode_switch_pending === true))) return;
            try {
                await mutation("/api/trial", {trial_id: id, decision, shortcut});
            } catch (error) {
                if (isPolkitCancelled(error)) {
                    showPolkitCancelled();
                    return;
                }
                throw error;
            }
        }

        function duration(content, initial) {
            const label = ui.node("label", "Trial duration in seconds (1–120) ");
            const seconds = ui.node("input");
            seconds.id = "trial-timeout";
            seconds.type = "number";
            seconds.min = "1";
            seconds.max = "120";
            seconds.required = true;
            seconds.value = String(initial);
            label.append(seconds);
            content.append(label, ui.node("p", "During the countdown, press F8 in this tab to undo the trial."));
            return () => {
                const timeout = seconds.valueAsNumber;
                if (!seconds.checkValidity() || !Number.isInteger(timeout)) throw new Error("Enter a whole number from 1 to 120.");
                return timeout;
            };
        }

        const changedOwners = "The selected installations changed. Review the displays again.";

        function checkGroup(sources, removals = []) {
            const current = api.workspace.displayDrafts();
            const available = new Set(api.workspace.getConnectors());
            const names = [...sources.map(s => s.origin.connector), ...removals.map(r => r.connector)];
            if (busy() || hasPending() || !sources.length || names.length < 2 ||
                (removals.length && names.length > 16) || new Set(names).size !== names.length ||
                !sources.every(s => available.has(s.origin.connector) && !api.statusBar.isMarked(s.origin.connector) &&
                    s.data.review.changed &&
                    (s.data.review.can_activate || s.data.review.can_experimental_activate || s.data.review.replacement_id) &&
                    current.some(d => s.key === d.key && s.revision === d.revision &&
                        s.data.review.replacement_id === d.data.review.replacement_id &&
                        s.origin.connector === d.origin.connector && s.original_hex === d.original_hex &&
                        s.data.edid_hex === d.data.edid_hex))) {
                throw new Error("The display selection or drafts changed. Review the displays again.");
            }
        }

        async function bootOwners(sources, removals, _opts = {}) {
            const bar = api.statusBar;
            let ok = true;
            if (bar.loading?.()) {
                ok = typeof bar.waitForRefresh === "function" ? await bar.waitForRefresh() : await bar.refresh();
                if (ok && !bar.problem?.()) ok = await bar.refresh();
            } else {
                ok = await bar.refresh();
            }
            if (!ok || bar.problem())
                throw new Error("Could not check saved installations. Refresh Installations and try again.");
            checkGroup(sources, removals);
            const {owners: managed, journal} = bar.removalInventory();
            if (journal) throw new Error("Group changes paused. Check the recovery record. " + journal);
            for (const prior of removals) {
                const record = managed.find(r => r.connector === prior.connector);
                // A trial may be confirmed without changing its installation ID.
                if (!record || record.transaction_pending || record.installation_id !== prior.installation_id ||
                    record.pending_confirmation !== prior.pending_confirmation || record.trial_boot_id !== prior.trial_boot_id ||
                    record.backup_path !== prior.backup_path) throw new Error(changedOwners);
            }
            const owners = {};
            for (const {origin: {connector}, data, original_hex} of sources) {
                const record = bar.status(connector);
                const required = data.review.replacement_id;
                if (required && (record?.installation_id !== required || !bar.verified(record) ||
                    record.persisted_hex !== original_hex))
                    throw new Error("The active installation on " + connector + " changed. Read the display again.");
                if (!record) continue;
                if (record.error || record.transaction_pending || record.service_reload_id || record.issues?.length)
                    throw new Error("Check " + connector + " in Installations before starting a new trial.");
                if (!record.installation_id) continue;
                if (typeof record.installation_id !== "string" || record.installed_method !== "systemd" ||
                    record.pending_confirmation || !record.backup_path)
                    throw new Error("Group replacement requires a systemd installation with a verified backup " +
                        "and no pending trial. Check " + connector + ".");
                owners[connector] = record.installation_id;
            }
            const ids = [...Object.values(owners), ...removals.map(r => r.installation_id)];
            if (new Set(ids).size !== ids.length) throw new Error(changedOwners);
            return owners;
        }

        function experimentalWarning(content, reviews, checkboxId, onChange) {
            const items = [];
            const seen = new Set();
            let hasExpReview = false;
            for (const review of reviews) {
                if (!review?.can_experimental_activate || review?.can_activate || review?.replacement_id) continue;
                hasExpReview = true;
                for (const raw of Array.isArray(review.experimental_issues) ? review.experimental_issues : []) {
                    const text = String((raw && typeof raw === "object" ? raw.message : raw) ?? "").trim();
                    if (!text || seen.has(text)) continue;
                    seen.add(text);
                    items.push(text);
                }
            }
            if (!hasExpReview) return null;
            if (!items.length) {
                items.push("These candidate settings exceed standard EDID safety limits and require experimental approval.");
            }
            const box = ui.node("div", null, "workspace-warning");
            box.append(ui.node("strong", "Experimental hardware settings"));
            const list = ui.node("ul", null, "guided-paths");
            for (const text of items) list.append(ui.node("li", text));
            box.append(list);
            const label = ui.node("label", null, "workspace-draft-label");
            const check = ui.node("input");
            check.type = "checkbox";
            check.id = checkboxId;
            check.checked = false;
            check.addEventListener("change", () => onChange(check.checked));
            label.append(check, "I understand these settings exceed standard EDID safety limits and want to continue with automatic recovery.");
            box.append(label);
            content.append(box);
            return {isApproved: () => check.checked, box: check};
        }

        async function reviewBootGroup(sources, displays, content, removals = [], allowExperimental = false) {
            const route = "/api/persist-group";
            checkGroup(sources, removals);
            const previous_ids = await bootOwners(sources, removals);
            const replacing = Object.keys(previous_ids).length > 0;
            const mixed = removals.length > 0;
            const anyExp = Boolean(allowExperimental || sources.some(s =>
                s.data.review.can_experimental_activate &&
                !s.data.review.can_activate &&
                !s.data.review.replacement_id));
            const payload = replacing ? {displays, previous_ids} : {displays};
            if (mixed) payload.removals = removals.map(({connector, installation_id}) => ({connector, installation_id}));
            if (anyExp) payload.allow_experimental = true;

            function targetsFor(response, installed) {
                const rows = response?.displays;
                const echoed = response?.removals;
                if ((mixed || echoed !== undefined) && (!Array.isArray(echoed) || echoed.length !== removals.length ||
                    removals.some((r, i) => echoed[i]?.connector !== r.connector ||
                        echoed[i].installation_id !== r.installation_id))) throw new Error(changedOwners);
                if (!Array.isArray(rows) || rows.length !== displays.length)
                    throw new Error("The installation response omitted a selected display.");
                return displays.map(({connector}) => {
                    const row = rows.find(r => r?.connector === connector);
                    if (!installed && row?.previous_installation_id !== previous_ids[connector]) throw new Error(changedOwners);
                    if (!Array.isArray(row?.paths) || !row.paths.length ||
                        !row.paths.every(p => typeof p === "string" && p.trim()) ||
                        (installed && (row.success !== true || typeof row.installation_id !== "string" ||
                            !row.installation_id || row.installation_id === previous_ids[connector] ||
                            typeof row.backup_path !== "string" || !row.backup_path.trim()))) {
                        throw new Error("Could not verify the installation details for " + connector + ".");
                    }
                    return row;
                });
            }

            let plan;
            try {
                plan = await post(route, {...payload, dry_run: true});
            } catch (error) {
                if (isPolkitCancelled(error)) {
                    showPolkitCancelled();
                    return;
                }
                throw error;
            }
            checkGroup(sources, removals);
            const review_sha256 = plan?.review_sha256;
            if (typeof review_sha256 !== "string" || !review_sha256)
                throw new Error("The server did not return a valid installation review.");
            const approvals = [];
            const approved = () => approvals.every(box => box.checked);
            if (anyExp && !allowExperimental) {
                const expGate = experimentalWarning(
                    content,
                    sources.map(s => s.data.review),
                    "group-boot-allow-experimental",
                    () => {
                        const btn = byId("confirm-group-boot");
                        if (btn) btn.disabled = !approved();
                    },
                );
                if (expGate) approvals.push(expGate.box);
            }
            function approval(verb, connector, id, record = null) {
                const label = ui.node("label", null, "workspace-draft-label");
                const box = ui.node("input");
                box.type = "checkbox";
                box.value = connector;
                approvals.push(box);
                box.addEventListener("change", () => { byId("confirm-group-boot").disabled = !approved(); });
                label.append(box, verb + " the systemd installation on " + installationHeadline(record, connector));
                const wrap = ui.node("div");
                wrap.append(label, techDetails([["Installation ID", id, true]]));
                return wrap;
            }
            targetsFor(plan, false).forEach((row, i) => {
                const heading = content.children[i].firstElementChild;
                if (row.previous_installation_id) {
                    const prevRec = api.statusBar?.status?.(row.connector) || null;
                    heading.after(approval("Replace", row.connector, row.previous_installation_id, prevRec));
                } else if (replacing || mixed) {
                    heading.after(ui.node("p", "New systemd installation"));
                }
                const files = ui.node("ul", null, "guided-paths");
                for (const path of row.paths) files.append(ui.node("li", path));
                content.children[i].append(ui.node("h4", "Planned files"), files);
            });
            for (const record of removals) {
                const card = ui.node("section", null, "trial-card");
                card.append(
                    ui.node("h3", installationHeadline(record, record.connector)),
                    approval("Remove", record.connector, record.installation_id, record),
                    ui.node("p", record.pending_confirmation ? "Pending trial. Removal ends this trial." : "Installed"),
                    techDetails([["Backup", record.backup_path, true]]),
                );
                if (!record.effective_hex) card.append(ui.node("p", "No current EDID"));
                if (record.issues.length) card.append(ui.node("p", record.issues.join(" "), "workspace-warning"));
                content.append(card);
            }
            const choice = await ui.dialog({
                title: mixed ? "Review systemd changes" :
                    replacing ? "Review systemd replacements for the next boot" : "Install systemd trials for the next boot?",
                wide: true, content,
                message: "No display changes now. " + (mixed ? "Removing an override stops it loading at startup. " +
                    "Earlier installations will not be restored for removed overrides. Existing backups stay unchanged. " : "") +
                    "On the first boot that runs recovery, a 5-minute (300 s) confirmation deadline timer starts automatically " +
                    "(with a 60-second warning) and reboots into recovery if a trial is not kept. " +
                    "Check each picture and keep each trial separately before it expires. " +
                    "On a later boot, recovery attempts to remove unconfirmed " +
                    "new installations." + (replacing ? " For unconfirmed replacements, recovery attempts to restore " +
                    "the previous configuration. Removing a trial yourself does not restore it." : ""),
                actions: [{label: "Cancel", value: null},
                    {label: mixed ? "Apply startup changes" : replacing ? "Replace and install trials" : "Install next-boot trials",
                        id: "confirm-group-boot", value: "install", danger: true, disabled: !approved()}],
            });
            if (choice !== "install" || !approved()) return;
            checkGroup(sources, removals);
            const latest = await bootOwners(sources, removals, {reuseCurrent: true});
            if (displays.some(({connector}) => latest[connector] !== previous_ids[connector])) throw new Error(changedOwners);
            let installed, refreshed;
            let cancelled = false;
            action = true;
            updateControls();
            try {
                installed = targetsFor(await post(route, {...payload, confirm: true, review_sha256}), true);
                if (mixed && removals.every(r => api.statusBar.isMarked(r.connector))) api.statusBar.clearMarks();
            } catch (error) {
                if (isPolkitCancelled(error)) {
                    cancelled = true;
                    showPolkitCancelled();
                    return;
                }
                if (!error.data?.needs_sudo) {
                    error.message += " Check every connector in Installations before trying again.";
                }
                if (typeof api.workspace?.reportError === "function") {
                    api.workspace.reportError(error, {
                        action: "persist-group",
                        connectors: displays.map(d => d.connector),
                        allowExport: true,
                    });
                    return;
                }
                throw error;
            } finally {
                action = false;
                updateControls();
                if (!cancelled) refreshed = await api.statusBar.refresh();
            }

            const checked = refreshed && !api.statusBar.problem() && !api.statusBar.loading();
            const summary = ui.node("div");
            for (const {connector, installation_id, backup_path} of installed) {
                const record = api.statusBar.status(connector);
                const matched = checked && record?.installation_id === installation_id &&
                    record.installed_method === "systemd" && record.activation === "enabled" &&
                    record.pending_confirmation === true && record.trial_boot_id === null &&
                    record.systemd_service_enabled === true && !record.error && !record.issues.length &&
                    record.transaction_pending === false && record.service_reload_id === null &&
                    record.backup_verified === true && record.backup_path === backup_path &&
                    record.persisted_hex === displays.find(d => d.connector === connector).edid_hex;
                summary.append(
                    ui.node("h3", installationHeadline(record, connector)),
                    matched ? ui.node("p", "Next-boot trial pending.") :
                        ui.node("p", "Refresh Installations to verify this record before restarting.", "workspace-warning"),
                    techDetails([
                        ["Installation ID", installation_id, true],
                        ["Backup", backup_path, true],
                    ]),
                );
            }
            for (const record of removals) {
                const {connector, installation_id, backup_path} = record;
                const absent = checked && !api.statusBar.owners().includes(connector);
                summary.append(
                    ui.node("h3", installationHeadline(record, connector)),
                    absent ? ui.node("p", "Startup override removed. The active display is unchanged.") :
                        ui.node("p", "Refresh Installations to verify removal before restarting.", "workspace-warning"),
                    techDetails([
                        ["Installation ID", installation_id, true],
                        ["Backup", backup_path, true],
                    ]),
                );
            }
            await ui.dialog({title: "Systemd installation results", content: summary,
                message: "Save each ID and backup path. Use Installations to check or remove a trial. " +
                    "Keep a trial only after checking the picture."});
        }

        function appendReviewWarnings(content, data) {
            const driverNote = data?.review?.driver_note || data?.driver_note || data?.review?.driver?.note || "";
            if (typeof driverNote === "string" && driverNote.trim()) {
                content.append(ui.node("p", driverNote.trim(), "workspace-warning"));
            }
            const alreadyShown = new Set([
                ...(Array.isArray(data?.review?.signal_stress_errors) ? data.review.signal_stress_errors : []),
                ...(Array.isArray(data?.review?.signal_stress_warnings) ? data.review.signal_stress_warnings : []),
            ].map(item => String(item ?? "").trim()).filter(Boolean));
            const stressWarnings = Array.isArray(data?.review?.stress_warnings)
                ? data.review.stress_warnings
                : (Array.isArray(data?.stress_warnings) ? data.stress_warnings : []);
            const filtered = stressWarnings.map(item => String(item ?? "").trim())
                .filter(text => text && !alreadyShown.has(text));
            if (filtered.length) {
                const box = ui.node("div", null, "workspace-warning");
                box.append(ui.node("strong", "Signal stress warnings"));
                const list = ui.node("ul", null, "guided-paths");
                for (const warning of filtered) list.append(ui.node("li", warning));
                box.append(list);
                content.append(box);
            }
        }

        function overrideReview(review) {
            const slot = review.live_override;
            if (!slot) return ui.node("p", "Existing override unavailable. A live trial requires an empty slot.",
                "workspace-warning");
            if (!slot.override_sha256) return ui.node("p", "Existing override slot is empty.");
            const state = slot.active ? "matches the reported EDID" :
                slot.replayable ? "differs from the reported EDID" : "could not be validated";
            const note = ui.node("div");
            note.append(ui.node("p", "Existing override " + state + "."),
                techDetails([["Existing override SHA-256", slot.override_sha256, true]]));
            if (!slot.replayable) note.append(ui.node("p",
                "Live trial unavailable. The driver may be unable to restore this override.", "workspace-warning"));
            return note;
        }

        async function reviewGroup(sources, removals = []) {
            checkGroup(sources, removals);
            const content = ui.node("div");
            const unsafePrior = sources.some(s => s.data.review.live_override?.replayable === false);
            const anyExp = sources.some(s =>
                s.data.review.can_experimental_activate &&
                !s.data.review.can_activate &&
                !s.data.review.replacement_id);
            const direct = !removals.length && !unsafePrior && sources.every(s =>
                s.data.review.can_activate ||
                (s.data.review.can_experimental_activate && !s.data.review.replacement_id));
            const durationSeconds = direct ? duration(content, 30) : null;
            const comparisons = ui.node("div");
            content.append(comparisons);
            const displays = [];
            const diffs = [];
            for (const {origin, data, original_hex} of sources) {
                const {connector} = origin;
                const {edid_hex, review_token} = data;
                const diff = await post("/api/diff", {original_hex, modified_hex: edid_hex});
                checkGroup(sources, removals);
                if (!diff.total_byte_changes) throw new Error("No changes to test on " + connector);
                const block = ui.node("section", null, "trial-card");
                block.append(ui.node("h3", displayLabel(connector, data)), ui.comparison(data, diff));
                appendReviewWarnings(block, data);
                if (!removals.length && (data.review.can_activate ||
                    (data.review.can_experimental_activate && !data.review.replacement_id))) {
                    block.append(overrideReview(data.review));
                }
                comparisons.append(block);
                displays.push({connector, origin, original_hex, edid_hex, review_token});
                diffs.push(diff);
            }
            if (removals.length) return reviewBootGroup(sources, displays, comparisons, removals, false);
            const expGate = anyExp ? experimentalWarning(
                content,
                sources.map(s => s.data.review),
                "group-allow-experimental",
                checked => {
                    const writeBtn = byId("start-group-trial");
                    const bootBtn = byId("check-group-boot");
                    if (writeBtn) writeBtn.disabled = !direct || !checked;
                    if (bootBtn) bootBtn.disabled = !checked;
                },
            ) : null;
            const choice = await ui.dialog({
                title: `Review ${sources.length} displays`, wide: true,
                message: direct ? "The trial requests one mode scan per display. Any screen may go blank. " +
                    "Keep the server running for timed recovery and check every picture before choosing Keep all. " +
                    "A next-boot trial has a separate installation review." :
                    unsafePrior ? "Check the existing overrides. A live trial requires a safe undo on every display." :
                    "An edit relies on a saved original. Only a next-boot replacement is available for this group.",
                content, actions: [{label: "Cancel", value: null},
                    {label: "Check next-boot trial", id: "check-group-boot", value: "boot", disabled: Boolean(expGate)},
                    {label: "Start group trial", id: "start-group-trial", value: "write", danger: true, disabled: !direct || Boolean(expGate)}],
            });
            if (expGate && !expGate.isApproved()) return;
            if (choice === "boot") return reviewBootGroup(sources, displays, comparisons, [], Boolean(expGate));
            if (choice !== "write" || !direct) return;
            checkGroup(sources);
            try {
                const body = {displays, confirm: true, timeout_seconds: durationSeconds()};
                if (expGate) body.allow_experimental = true;
                await mutation("/api/write-group", body, sources, {diffs});
            } catch (error) {
                if (isPolkitCancelled(error)) {
                    showPolkitCancelled();
                    return;
                }
                if (typeof api.workspace?.reportError === "function") {
                    api.workspace.reportError(error, {
                        action: "write-group",
                        connectors: displays.map(d => d.connector),
                        allowExport: true,
                    });
                    return;
                }
                throw error;
            }
        }

        function normalizeTargetMode(raw) {
            if (!raw || typeof raw !== "object") return null;
            const width = Number(raw.width);
            const height = Number(raw.height);
            const refresh_hz = Number(raw.refresh_hz);
            if (!Number.isInteger(width) || width < 320 || width > 16384) return null;
            if (!Number.isInteger(height) || height < 320 || height > 16384) return null;
            if (!Number.isFinite(refresh_hz) || refresh_hz < 10 || refresh_hz > 1000) return null;
            return {width, height, refresh_hz, retrain_only: Boolean(raw.retrain_only)};
        }

        function modeCandidateFromSignal(sig) {
            if (!sig || typeof sig !== "object") return null;
            const width = Number(sig.width);
            const height = Number(sig.height);
            const rawHz = Number(sig.hz ?? sig.nominal_hz ?? sig.rate ?? sig.refresh_hz);
            if (!Number.isInteger(width) || width < 320 || width > 16384) return null;
            if (!Number.isInteger(height) || height < 320 || height > 16384) return null;
            if (!Number.isFinite(rawHz) || rawHz < 10 || rawHz > 1000) return null;
            return {width, height, refresh_hz: Number(rawHz.toFixed(3))};
        }

        function buildModeOptions(connector, data) {
            const doc = data?.document;
            const originalDoc = api.workspace?.originalDocument?.();
            const originalKeys = new Set();
            for (const mode of Array.isArray(originalDoc?.modes) ? originalDoc.modes : []) {
                const parsed = modeCandidateFromSignal(mode?.signal);
                if (parsed) originalKeys.add(`${parsed.width}x${parsed.height}@${parsed.refresh_hz.toFixed(2)}`);
            }
            const seen = new Set();
            const added = [];
            const preferred = [];
            const rest = [];
            for (const mode of Array.isArray(doc?.modes) ? doc.modes : []) {
                if (mode?.signal?.interlaced) continue;
                const parsed = modeCandidateFromSignal(mode?.signal);
                if (!parsed) continue;
                const key = `${parsed.width}x${parsed.height}@${parsed.refresh_hz.toFixed(2)}`;
                if (seen.has(key)) continue;
                seen.add(key);
                const isNew = originalKeys.size > 0 && !originalKeys.has(key);
                const isPref = Boolean(mode?.preferred);
                const tags = [];
                if (isNew) tags.push("new");
                if (isPref) tags.push("preferred");
                const hzLabel = Number(parsed.refresh_hz.toFixed(2));
                const text = `${parsed.width}\u00d7${parsed.height} @ ${hzLabel} Hz` +
                    (tags.length ? ` (${tags.join(", ")})` : "");
                const option = {label: text, target: {...parsed, retrain_only: false}};
                if (isNew) added.push(option);
                else if (isPref) preferred.push(option);
                else rest.push(option);
            }
            rest.sort((a, b) =>
                (b.target.width * b.target.height) - (a.target.width * a.target.height) ||
                b.target.refresh_hz - a.target.refresh_hz
            );
            const options = [...added, ...preferred, ...rest].slice(0, 24);
            const liveReading = window.EDIDWIZ?.signal?.getLast?.(connector) || null;
            const currentMode = modeCandidateFromSignal(liveReading);
            if (currentMode) {
                const hzLabel = Number(currentMode.refresh_hz.toFixed(2));
                options.push({
                    label: `Retrain current mode (${currentMode.width}\u00d7${currentMode.height} @ ${hzLabel} Hz)`,
                    target: {
                        width: currentMode.width,
                        height: currentMode.height,
                        refresh_hz: currentMode.refresh_hz,
                        retrain_only: true,
                    },
                });
            }
            return options;
        }

        function modeSwitchControls(content, connector, data, initialTargetMode = null) {
            const options = buildModeOptions(connector, data);
            const preselected = normalizeTargetMode(initialTargetMode);
            let preselectedIndex = -1;
            if (preselected) {
                preselectedIndex = options.findIndex(opt =>
                    opt.target.width === preselected.width &&
                    opt.target.height === preselected.height &&
                    Math.abs(opt.target.refresh_hz - preselected.refresh_hz) < 0.05 &&
                    Boolean(opt.target.retrain_only) === Boolean(preselected.retrain_only)
                );
                if (preselectedIndex < 0) {
                    const hzLabel = Number(preselected.refresh_hz.toFixed(2));
                    const text = preselected.retrain_only
                        ? `Retrain current mode (${preselected.width}\u00d7${preselected.height} @ ${hzLabel} Hz)`
                        : `${preselected.width}\u00d7${preselected.height} @ ${hzLabel} Hz`;
                    options.unshift({label: text, target: {...preselected}});
                    preselectedIndex = 0;
                }
            }
            const box = ui.node("div", null, "trial-modeset-box");
            const label = ui.node("label", null, "trial-modeset-label");
            const check = ui.node("input");
            check.type = "checkbox";
            check.id = "trial-auto-modeset";
            check.checked = preselectedIndex >= 0;
            check.disabled = options.length === 0;
            label.append(check, "Switch compositor to mode during trial (and revert on Undo or timeout)");
            const select = ui.node("select");
            select.id = "trial-modeset-select";
            select.setAttribute("aria-label", "Target mode for compositor switch");
            if (options.length === 0) {
                const emptyOpt = new Option("No candidate modes available to switch to", "");
                emptyOpt.disabled = true;
                emptyOpt.selected = true;
                select.append(emptyOpt);
            } else {
                for (let i = 0; i < options.length; i++) {
                    select.append(new Option(options[i].label, String(i)));
                }
                if (preselectedIndex >= 0) select.value = String(preselectedIndex);
            }
            select.disabled = !check.checked || options.length === 0;
            check.addEventListener("change", () => {
                select.disabled = !check.checked || options.length === 0;
            });
            box.append(label, select);
            if (options.length === 0) {
                box.append(ui.node(
                    "p",
                    "No candidate display modes were found in this EDID to switch to automatically.",
                    "guided-hint trial-modeset-empty",
                ));
            }
            content.append(box);
            return () => {
                if (!check.checked || options.length === 0) return null;
                const picked = options[Number(select.value)];
                return picked ? {...picked.target} : null;
            };
        }

        async function start(options = {}) {
            if (!options?.fromGuided && api.recovery?.busy?.()) {
                throw new Error("Finish the current action before starting a display trial.");
            }
            if (busy()) throw new Error("Resolve the current trial before testing another override.");
            const source = snapshot();
            const {payload, data} = await reviewDelivery();
            fresh(source);
            const diff = await post("/api/diff", {original_hex: source.original_hex, modified_hex: data.edid_hex});
            fresh(source);
            const connector = source.origin.connector;
            const content = ui.node("div");
            // Show the fresh server review and diff bound to this one-time ticket.
            content.append(ui.comparison(data, diff));
            appendReviewWarnings(content, data);
            content.append(overrideReview(data.review));
            const blocked = data.review.live_override?.replayable === false;
            const isExp = Boolean(
                data.review.can_experimental_activate && !data.review.can_activate && !data.review.replacement_id
            );
            const expGate = isExp ? experimentalWarning(
                content,
                [data.review],
                "trial-allow-experimental",
                checked => {
                    const startBtn = byId("start-display-trial");
                    if (startBtn) startBtn.disabled = blocked || !checked;
                },
            ) : null;
            const durationSeconds = blocked ? null : duration(content, 15);
            const readTargetMode = blocked ? null : modeSwitchControls(content, connector, data);
            const choice = await ui.dialog({
                title: `Test a live override on ${displayLabel(connector, data)}?`,
                message: "The trial requests one mode scan. The screen may go blank. Keep rechecks the EDID without " +
                    "another scan. Press F8 at any time during the test to undo immediately. " +
                    "An independent out-of-process watchdog automatically reverts the display if the timer expires or the app stops.",
                content, wide: true, actions: [{label: "Cancel", value: null},
                    {label: "Start trial", id: "start-display-trial", value: "write", danger: true, disabled: blocked || Boolean(expGate)}],
            });
            if (choice !== "write" || blocked || (expGate && !expGate.isApproved())) return;
            fresh(source);
            if (!readyForDevice() || hasPending()) throw new Error("The display changed. Read it again.");
            try {
                const body = {...payload, connector, confirm: true, timeout_seconds: durationSeconds()};
                if (expGate) body.allow_experimental = true;
                const targetMode = readTargetMode ? readTargetMode() : null;
                if (targetMode) body.target_mode = targetMode;
                await mutation("/api/write", body, source, {diff});
            } catch (error) {
                if (isPolkitCancelled(error)) {
                    showPolkitCancelled();
                    return;
                }
                if (typeof api.workspace?.reportError === "function") {
                    if (!(error?.status === 403 && error?.data?.polkit_reason)) invalidate();
                    api.workspace.reportError(error, {action: "write", connector, allowExport: true});
                    return;
                }
                throw error;
            }
        }

        function normalizeDiffForModal(diff) {
            if (!diff || typeof diff !== "object") {
                return {total_byte_changes: 0, total_field_changes: 0, field_diffs: [], byte_changes: []};
            }
            return {
                ...diff,
                total_byte_changes: Number.isInteger(diff.total_byte_changes) ? diff.total_byte_changes : 0,
                total_field_changes: Number.isInteger(diff.total_field_changes) ? diff.total_field_changes : 0,
                field_diffs: Array.isArray(diff.field_diffs) ? diff.field_diffs : [],
                byte_changes: Array.isArray(diff.byte_changes) ? diff.byte_changes : [],
            };
        }

        async function runCandidateTrial(options = {}) {
            const {
                connector: optConnector = "",
                payload: optPayload = null,
                edidHex: optEdidHex = "",
                originalHex: optOriginalHex = "",
                edidSha256: optEdidSha256 = "",
                review: optReview = null,
                diff: optDiff = null,
                overrideReview: optOverrideReview = null,
                data: optData = null,
                candidate = null,
                label = "",
                targetMode = null,
                timeoutSeconds = 15,
                source: optSource = null,
            } = (options && typeof options === "object") ? options : {};

            if (api.recovery?.busy?.()) {
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: "Finish the current action before starting a display trial.",
                };
            }
            if (busy()) {
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: "Resolve the current trial before testing another candidate.",
                };
            }

            const snap = snapshot();
            const cand = candidate && typeof candidate === "object" ? candidate : null;
            const baseSnap = optSource || snap;
            if (!baseSnap || !readyForDevice() || hasPending()) {
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: "Read and bind a connected display before testing a candidate.",
                };
            }

            const initialOrigin = baseSnap.origin;
            const hasExplicitCandidate = Boolean(optPayload || cand?.payload || cand?.data || optData || optEdidHex);
            let payload;
            let data;
            let review;
            let diff;
            let connector;
            let originalHex;
            let edidHex;
            let edidSha256;
            let origin;

            try {
                if (!hasExplicitCandidate) {
                    const delivered = await reviewDelivery();
                    fresh(baseSnap);
                    payload = delivered.payload;
                    data = delivered.data;
                    review = data.review;
                    connector = optConnector || baseSnap.origin.connector;
                    origin = payload.origin || baseSnap.origin;
                    originalHex = baseSnap.original_hex;
                    edidHex = data.edid_hex;
                    edidSha256 = optEdidSha256 || review?.sha256 || "";
                    diff = optDiff || await post("/api/diff", {original_hex: originalHex, modified_hex: edidHex});
                    fresh(baseSnap);
                } else {
                    data = optData || cand?.data || null;
                    payload = optPayload || cand?.payload || null;
                    review = optReview || cand?.review || data?.review || null;
                    connector = optConnector || payload?.connector || cand?.origin?.connector || baseSnap.origin?.connector || "";
                    origin = payload?.origin || cand?.origin || baseSnap.origin;
                    originalHex = optOriginalHex || payload?.original_hex || cand?.original_hex || baseSnap.original_hex || "";
                    edidHex = optEdidHex || payload?.edid_hex || data?.edid_hex || "";
                    if (!connector || !origin || !originalHex || !edidHex) {
                        throw new Error("Candidate EDID or connector details are incomplete.");
                    }
                    let reviewToken = payload?.review_token || data?.review_token || "";
                    if (!reviewToken || !review) {
                        const reviewedData = await post("/api/modify", {
                            original_hex: originalHex,
                            origin,
                            edid_hex: edidHex,
                            modifications: [],
                        });
                        if (!readyForDevice() || hasPending() || !sameOrigin(snapshot()?.origin, initialOrigin)) {
                            throw new Error("The display changed. Read it again.");
                        }
                        data = reviewedData;
                        review = reviewedData.review;
                        reviewToken = reviewedData.review_token;
                    }
                    payload = {
                        ...(payload && typeof payload === "object" ? payload : {}),
                        original_hex: originalHex,
                        origin,
                        edid_hex: edidHex,
                        review_token: reviewToken,
                    };
                    edidSha256 = optEdidSha256 || review?.sha256 || data?.document?.sha256 || (await sha256Hex(edidHex));
                    const normalizedReview = review && typeof review === "object"
                        ? (edidSha256 && !review.sha256 ? {...review, sha256: edidSha256} : review)
                        : (edidSha256 ? {sha256: edidSha256} : null);
                    review = normalizedReview;
                    if (!data || typeof data !== "object") {
                        data = {
                            edid_hex: edidHex,
                            size_bytes: Math.floor(edidHex.length / 2),
                            review: normalizedReview,
                            document: baseSnap?.data?.document || null,
                        };
                    } else if (normalizedReview && data.review !== normalizedReview) {
                        data = {...data, review: normalizedReview};
                    }
                    diff = optDiff || cand?.overallDiff || null;
                    if (!diff || !Array.isArray(diff.field_diffs)) {
                        diff = await post("/api/diff", {original_hex: originalHex, modified_hex: edidHex});
                        if (!readyForDevice() || hasPending() || !sameOrigin(snapshot()?.origin, initialOrigin)) {
                            throw new Error("The display changed. Read it again.");
                        }
                    }
                }
            } catch (error) {
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: error?.message || "Could not review candidate delivery.",
                };
            }

            if (review?.changed === false) {
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: "Candidate edits leave the EDID unchanged.",
                };
            }

            const effectiveOverride = (optOverrideReview && typeof optOverrideReview === "object" && !(optOverrideReview instanceof Node))
                ? ("live_override" in optOverrideReview ? optOverrideReview : {live_override: optOverrideReview})
                : review;
            if (effectiveOverride?.live_override?.replayable === false) {
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: "Existing override slot cannot be safely replayed.",
                };
            }

            const isExp = Boolean(
                review?.can_experimental_activate && !review?.can_activate && !review?.replacement_id
            );
            if (review && !review.can_activate && !isExp) {
                const errs = Array.isArray(review.hard_blocking_errors) && review.hard_blocking_errors.length
                    ? review.hard_blocking_errors
                    : (Array.isArray(review.activation_errors) ? review.activation_errors : []);
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: errs.join(" ") || "Candidate edits cannot be tested on this display.",
                };
            }

            const cleanLabel = typeof label === "string" && label.trim() ? label.trim() : "";
            const modalDiff = normalizeDiffForModal(diff);
            const content = ui.node("div");
            if (cleanLabel) {
                content.append(ui.node("p", `Candidate: ${cleanLabel}`, "workspace-message"));
            }
            content.append(ui.comparison(data?.review ? data : null, modalDiff));
            appendReviewWarnings(content, data);
            if (optOverrideReview instanceof Node) {
                content.append(optOverrideReview);
            } else if (effectiveOverride) {
                content.append(overrideReview(effectiveOverride));
            }

            const expGate = isExp ? experimentalWarning(
                content,
                [review],
                "trial-allow-experimental",
                checked => {
                    const startBtn = byId("start-display-trial");
                    if (startBtn) startBtn.disabled = !checked;
                },
            ) : null;
            const initialTimeout = Number.isInteger(timeoutSeconds) && timeoutSeconds >= 1 && timeoutSeconds <= 120
                ? timeoutSeconds
                : 15;
            const durationSeconds = duration(content, initialTimeout);
            const safeRequestedMode = normalizeTargetMode(targetMode);
            const readTargetMode = modeSwitchControls(content, connector, data, safeRequestedMode);

            let choice;
            try {
                choice = await ui.dialog({
                    title: cleanLabel
                        ? `Test "${cleanLabel}" on ${displayLabel(connector, data)}?`
                        : `Test a live override on ${displayLabel(connector, data)}?`,
                    message: "The trial requests one mode scan. The screen may go blank. Keep rechecks the EDID without " +
                        "another scan. Press F8 at any time during the test to undo immediately. " +
                        "An independent out-of-process watchdog automatically reverts the display if the timer expires or the app stops.",
                    content,
                    wide: true,
                    actions: [
                        {label: "Cancel", value: null},
                        {
                            label: "Start trial",
                            id: "start-display-trial",
                            value: "write",
                            danger: true,
                            disabled: Boolean(expGate),
                        },
                    ],
                });
            } catch (error) {
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: error?.message || "Could not open trial confirmation dialog.",
                };
            }
            if (choice !== "write" || (isExp && (!expGate || !expGate.isApproved()))) {
                return {
                    state: "cancelled",
                    signal_summary: null,
                    trial_id: null,
                    error: null,
                };
            }

            let timeout;
            try {
                timeout = durationSeconds();
            } catch (error) {
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: error?.message || "Enter a whole number from 1 to 120.",
                };
            }

            if (!readyForDevice() || hasPending() || !sameOrigin(snapshot()?.origin, initialOrigin)) {
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: "The display changed. Read it again.",
                };
            }

            const body = {...payload, connector, confirm: true, timeout_seconds: timeout};
            if (isExp && expGate?.isApproved()) body.allow_experimental = true;
            const safeMode = readTargetMode ? readTargetMode() : safeRequestedMode;
            if (safeMode) body.target_mode = safeMode;

            const effectiveSource = {
                origin,
                original_hex: originalHex,
                edidSha256,
                overallDiff: modalDiff,
                data: {
                    ...(data && typeof data === "object" ? data : {}),
                    edid_hex: edidHex,
                    review: {
                        ...(review && typeof review === "object" ? review : {}),
                        sha256: edidSha256 || review?.sha256 || "",
                    },
                },
            };
            const extraMeta = {
                label: cleanLabel || null,
                diff: modalDiff,
                edidSha256: effectiveSource.data.review.sha256,
            };
            const priorTrialIds = new Set(recent.map(t => t.trial_id));

            let result;
            try {
                result = await mutation("/api/write", body, effectiveSource, extraMeta);
            } catch (error) {
                if (isPolkitCancelled(error)) {
                    showPolkitCancelled();
                    return {
                        state: "cancelled",
                        signal_summary: null,
                        trial_id: null,
                        error: polkitCancelledMessage,
                    };
                }
                const targetSha = effectiveSource.data.review.sha256;
                const recovered = (!unknown && connector && targetSha)
                    ? recent.find(t =>
                        !priorTrialIds.has(t.trial_id) &&
                        !t.targets &&
                        t.connector === connector &&
                        t.sha256 === targetSha &&
                        (running.has(t.state) || (!error?.data && finishedSignalStates.has(t.state)))
                    )
                    : null;
                if (recovered) {
                    captureTrialArtifacts(recovered, body, effectiveSource, extraMeta);
                    if (finishedSignalStates.has(recovered.state)) {
                        recordSettledProbe(recovered);
                    } else {
                        open();
                    }
                    result = recovered;
                } else {
                    const errData = error?.data && typeof error.data === "object" ? error.data : {};
                    if (typeof api.workspace?.reportError === "function" &&
                        (errData.needs_sudo || errData.rollback_failed || errData.backup_path || errData.sudo_command)) {
                        api.workspace.reportError(error, {action: "write", connector, allowExport: true});
                    }
                    return {
                        state: errData.rollback_failed === true ? "rollback_failed" : "failed",
                        signal_summary: null,
                        trial_id: errData.trial_id || null,
                        error: error?.message || errData.error || "Could not start display trial.",
                        status: error?.status ?? null,
                        needs_sudo: Boolean(errData.needs_sudo),
                        sudo_command: errData.sudo_command || null,
                        rollback_failed: Boolean(errData.rollback_failed),
                        backup_path: errData.backup_path || null,
                    };
                }
            }
            if (!result) {
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: "Display trial did not start.",
                };
            }
            const settled = finishedSignalStates.has(result.state)
                ? result
                : await waitForTrialSettled(result.trial_id, timeout);
            const sig = settled?.signal_after || null;
            return {
                state: settled?.state || "failed",
                signal_summary: sig?.summary || null,
                signal_after: sig,
                trial_id: settled?.trial_id || result.trial_id || null,
                error: settled?.error || null,
            };
        }

        function onVisibilityChange() {
            if (document.hidden) {
                stopSignalPolling();
                return;
            }
            if (serverStopped || pollHalted) return;
            retryAttempts = 0;
            run(() => synchronize(false));
            scheduleSignalPolling();
        }

        function onServerStopped() {
            serverStopped = true;
            pollHalted = true;
            generation++;
            clearTimeout(timer);
            stopSignalPolling();
            unmountAllPatterns();
            trialArtifacts.clear();
            recordedProbeKeys.clear();
            latestRefreshSeqByTrial.clear();
            failSettledWaiters("Server stopped.");
            document.removeEventListener("visibilitychange", onVisibilityChange);
            document.removeEventListener("edid-probe-log-cleared", clearTrialArtifacts);
            renderSyncError();
        }

        function init() {
            api.batch = Object.freeze({review: reviewGroup});
            api.clearTrialArtifacts = clearTrialArtifacts;
            panel.addEventListener("close", () => {
                clearObservations();
                stopSignalPolling();
                unmountAllPatterns();
            });
            document.body.append(panel);
            document.addEventListener("keydown", undoWithKey);
            document.addEventListener("edid-server-stopped", onServerStopped);
            document.addEventListener("edid-probe-log-cleared", clearTrialArtifacts);
            byId("mod-write-btn").addEventListener("click", () => run(start));
            statusButton.addEventListener("click", () => {
                if (serverStopped) return;
                pollHalted = false;
                retryAttempts = 0;
                lastAnnouncedError = "";
                if (recent.length || unknown) open();
                run(() => synchronize(true));
            });
            document.addEventListener("visibilitychange", onVisibilityChange);
            run(async () => {
                await synchronize(false);
                if (recent.some(t => running.has(t.state) || t.state === "rollback_failed")) open();
            });
        }
        return {
            init,
            busy,
            start,
            runCandidateTrial,
            status: currentTrialStatus,
            isUnknown: () => unknown,
            isActive: () => recent.some(t => running.has(t.state)),
            isActing: () => action,
        };
    };
})();
