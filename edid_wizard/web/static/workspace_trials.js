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
        let unknown = true;
        let lastSyncError = "";
        let lastAnnouncedError = "";
        let pollHalted = false;
        let serverStopped = false;
        let retryAttempts = 0;
        let timer = null;
        let generation = 0;
        let recent = [];
        const cards = new Map();
        const trialStates = new Map();
        const finishedSignalConnectors = new Set();
        const pushedPendingSignals = new Map();
        const pendingIdentityActions = [];
        let signalRefreshPending = false;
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

        function pushPendingSignals(list) {
            const applyReading = window.EDIDWIZ?.signal?.applyReading;
            const liveKeys = new Set();
            for (const trial of list) {
                if (trial.state !== "pending") continue;
                for (const item of targets(trial)) {
                    if (!item?.connector || !item.signal_after) continue;
                    const key = `${trial.trial_id}:${item.connector}`;
                    liveKeys.add(key);
                    const sigKey = JSON.stringify(item.signal_after);
                    if (pushedPendingSignals.get(key) === sigKey) continue;
                    pushedPendingSignals.set(key, sigKey);
                    if (typeof applyReading === "function") {
                        try {
                            applyReading(item.connector, item.signal_after, {trialActive: true});
                        } catch (_) { /* Best-effort signal push must not disrupt trial state. */ }
                    }
                }
            }
            for (const key of pushedPendingSignals.keys()) {
                if (!liveKeys.has(key)) pushedPendingSignals.delete(key);
            }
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

        function recordTrialStates(list, fromMutation = false) {
            const liveIds = new Set();
            for (const trial of list) {
                liveIds.add(trial.trial_id);
                const previous = trialStates.get(trial.trial_id);
                const transitioned = running.has(previous) || (fromMutation && previous === undefined);
                if (finishedSignalStates.has(trial.state) && transitioned) {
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
            for (const id of trialStates.keys()) {
                if (!liveIds.has(id)) trialStates.delete(id);
            }
            pushPendingSignals(list);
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
            undo.dataset.decision = "undo";
            keep.dataset.decision = "keep";
            controls.append(undo, keep);
            const check = ui.button("Check current state", () => run(() => observe(id)));
            const current = ui.node("div");
            current.setAttribute("aria-live", "polite");
            container.append(name, state, controls, details, check, current);
            const card = {container, name, state, details, controls, keep, undo, observe: check, current};
            cards.set(id, card);
            return card;
        }

        function render() {
            renderSyncError();
            const checkingDisabled = busy();
            const ids = new Set(recent.map(t => t.trial_id));
            for (const [id, card] of cards) {
                if (!ids.has(id)) {
                    card.container.remove();
                    cards.delete(id);
                }
            }
            const shortcut = shortcutTarget();
            const polkitAvailable = Boolean(api.workspace?.getCapabilities?.()?.polkit_available);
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
                const name = trial.targets ? `all ${trial.targets.length} displays` : displayLabel(trial.connector);
                const check = trial.targets ? "Check every picture." : "Check the picture.";
                const prompt = `${check} ${trial.seconds_remaining} seconds remain. ` +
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
                const key = JSON.stringify([trial.state, trial.revert_reason ?? null, polkitAvailable,
                    trial.emergency_baseline_replayed ?? false, hasSignalRenderer, trial.targets ??
                    [trial.sha256, trial.backup_path, trial.recovery_preview_command, trial.recovery,
                        trial.emergency_baseline_replayed ?? false,
                        trial.signal_before ?? null, trial.signal_after ?? null, trial.signal_diff ?? null]]);
                if (card.key !== key) {
                    card.key = key;
                    card.details.replaceChildren(describe(trial));
                }
                for (const button of card.details.querySelectorAll("button")) button.disabled = checkingDisabled;
                card.keep.textContent = trial.targets ? "Keep all" : "Keep";
                card.undo.textContent = trial.targets ? "Undo all" : "Undo now";
                card.controls.hidden = !pending;
                card.undo.disabled = action || unknown || !pending;
                card.keep.disabled = card.undo.disabled || !trial.apply_verified;
                card.keep.setAttribute("aria-label", "Keep " + name);
                card.undo.setAttribute("aria-label", "Undo " + name);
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
            if (action || serverStopped || pollHalted) return;
            if (recent.some(t => running.has(t.state))) {
                timer = window.setTimeout(() => run(() => synchronize(false)), 900);
            } else if (unknown && retryAttempts < 5) {
                const delay = Math.min(30000, 1500 * (2 ** retryAttempts));
                retryAttempts++;
                timer = window.setTimeout(() => run(() => synchronize(false)), delay);
            }
        }

        async function synchronize(show = false) {
            if (syncing || action || serverStopped) return;
            syncing = true;
            renderSyncError();
            const order = generation;
            try {
                const result = await request("/api/trials");
                if (order !== generation || serverStopped) return;
                if (!Array.isArray(result.trials) || !result.trials.every(valid)) {
                    throw new Error("Could not verify the state of the last display trial.");
                }
                recent = result.trials;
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
                if (show && recent.length) open();
            } catch (error) {
                if (order === generation && !serverStopped) {
                    unknown = true;
                    const msg = error?.message || "Could not check trial status.";
                    lastSyncError = msg;
                    if (error?.status === 401 || error?.status === 403) {
                        pollHalted = true;
                        clearTimeout(timer);
                    }
                    render();
                    if (msg !== lastAnnouncedError) {
                        lastAnnouncedError = msg;
                        notify(msg, "error");
                    }
                }
            } finally {
                syncing = false;
                renderSyncError();
                if (!serverStopped) schedule();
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
            if (!payload.displays) return result.connector === payload.connector && result.sha256 === source.data.review.sha256;
            return result.targets?.length === payload.displays.length && result.targets.every((t, i) =>
                t.connector === payload.displays[i].connector && t.sha256 === source[i].data.review.sha256);
        }

        async function mutation(route, payload, source = null) {
            if (action) return;
            generation++;
            action = true;
            clearTimeout(timer);
            clearObservations();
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
                accept(result);
                if (!payload.trial_id) open();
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
                    accept(error.data);
                    open();
                } else if (definitivePreOp) {
                    preOpRefusal = true;
                    staleBinding = error?.status === 409 && /changed|read and review/i.test(error?.message || "");
                } else {
                    lost = true;
                    unknown = true;
                }
                throw error;
            } finally {
                action = false;
                if (staleBinding || (!cancelled && !preOpRefusal && (payload.displays || (source && snapshot()?.origin === source.origin)))) {
                    invalidate();
                }
                render();
                await flushIdentityActions();
                flushSignalRefresh();
                if (lost) await synchronize(true);
                else schedule();
            }
        }

        async function decide(id, decision, shortcut) {
            const trial = recent.find(item => item.trial_id === id);
            if (action || unknown || !awaitingDecision(trial) || (decision === "keep" && !trial.apply_verified)) return;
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
            for (const review of reviews) {
                if (!review?.can_experimental_activate || review?.can_activate || review?.replacement_id) continue;
                for (const raw of Array.isArray(review.experimental_issues) ? review.experimental_issues : []) {
                    const text = String((raw && typeof raw === "object" ? raw.message : raw) ?? "").trim();
                    if (!text || seen.has(text)) continue;
                    seen.add(text);
                    items.push(text);
                }
            }
            if (!items.length) return null;
            const box = ui.node("div", null, "workspace-warning");
            box.append(ui.node("strong", "Experimental hardware settings"));
            const list = ui.node("ul", null, "guided-paths");
            for (const text of items) list.append(ui.node("li", text));
            box.append(list);
            const label = ui.node("label", null, "workspace-draft-label");
            const check = ui.node("input");
            check.type = "checkbox";
            check.id = checkboxId;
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
                await mutation("/api/write-group", body, sources);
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
                await mutation("/api/write", body, source);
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

        function onVisibilityChange() {
            if (document.hidden || serverStopped || pollHalted) return;
            retryAttempts = 0;
            run(() => synchronize(false));
        }

        function onServerStopped() {
            serverStopped = true;
            pollHalted = true;
            generation++;
            clearTimeout(timer);
            document.removeEventListener("visibilitychange", onVisibilityChange);
            renderSyncError();
        }

        function init() {
            api.batch = Object.freeze({review: reviewGroup});
            panel.addEventListener("close", clearObservations);
            document.body.append(panel);
            document.addEventListener("keydown", undoWithKey);
            document.addEventListener("edid-server-stopped", onServerStopped);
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
            status: currentTrialStatus,
            isUnknown: () => unknown,
            isActive: () => recent.some(t => running.has(t.state)),
            isActing: () => action,
        };
    };
})();
