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
        const finishedSignalStates = new Set(["kept", "reverted", "failed"]);
        const polkitCancelledMessage = "Authentication was cancelled. No changes were made.";
        const messages = {
            starting: "Waiting for Linux to report the new EDID.",
            keeping: "Rechecking the reported EDID without another mode scan.",
            reverting: "Restoring the previous state.",
            kept: "The server kept the temporary override. Linux reported the requested EDID at that time.",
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
            retryAttempts = 0;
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
        let retryAttempts = 0;
        let timer = null;
        let generation = 0;
        let recent = [];
        const cards = new Map();
        const trialStates = new Map();
        const finishedSignalConnectors = new Set();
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

        function recordTrialStates(list, fromMutation = false) {
            const liveIds = new Set();
            for (const trial of list) {
                liveIds.add(trial.trial_id);
                const previous = trialStates.get(trial.trial_id);
                if (finishedSignalStates.has(trial.state) &&
                    (running.has(previous) || (fromMutation && previous === undefined))) {
                    signalRefreshPending = true;
                    for (const item of targets(trial)) {
                        if (item?.connector) finishedSignalConnectors.add(item.connector);
                    }
                }
                trialStates.set(trial.trial_id, trial.state);
            }
            for (const id of trialStates.keys()) {
                if (!liveIds.has(id)) trialStates.delete(id);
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
            };
        }

        function renderSyncError() {
            const show = unknown && Boolean(lastSyncError);
            syncErrorBox.hidden = !show;
            syncErrorText.textContent = show ? "Trial status unavailable: " + lastSyncError : "";
            syncRetryBtn.disabled = syncing || action;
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

        async function recoverTarget(id, item, operation) {
            if (busy() || !panel.open) return;
            const route = "/api/trial/recovery";
            const request = {trial_id: id, connector: item.connector, action: operation};
            const correct = row => row?.trial_id === id && row.connector === item.connector && row.action === operation;
            const hash = value => typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
            const bypass = operation === "bypass";
            generation++;
            action = true;
            render();
            let submitted = false;
            let cancelled = false;
            try {
                const plan = await post(route, {...request, dry_run: true});
                if (!panel.open) return;
                const priorSlot = !bypass && !!plan && plan.override_sha256 === plan.restore_override_sha256;
                const retry = priorSlot && plan.edid_sha256 === item.sha256;
                const returned = priorSlot && plan.edid_sha256 === plan.restore_edid_sha256;
                if (!correct(plan) || plan.dry_run !== true || plan.backup_path !== item.backup_path ||
                    !hash(plan.review_sha256) || !hash(plan.metadata_sha256) || !hash(item.sha256) ||
                    plan.verify_returned !== returned || (plan.override_sha256 !== item.sha256 && !retry && !returned) ||
                    plan.connected !== true ||
                    (plan.edid_sha256 !== null && !hash(plan.edid_sha256)) ||
                    (!bypass && !hash(plan.restore_edid_sha256)) ||
                    (plan.restore_override_sha256 !== null && !hash(plan.restore_override_sha256))) {
                    throw new Error("The recovery preview does not match this display and trial.");
                }
                const content = ui.node("div");
                content.append(ui.node("p", "Trial backup " + plan.backup_path, "workspace-command"),
                    ui.node("p", "Current override SHA-256 " + (plan.override_sha256 || "empty"), "workspace-digest"),
                    ui.node("p", "Reported EDID SHA-256 " + (plan.edid_sha256 || "unavailable"), "workspace-digest"));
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
                    content.append(ui.node("p", "Restore reported EDID SHA-256 " + plan.restore_edid_sha256, "workspace-digest"),
                        ui.node("p", plan.restore_override_sha256 ?
                            "Restore previous override SHA-256 " + plan.restore_override_sha256 :
                            "Restore an empty override slot.", "workspace-digest"));
                }
                const choice = await ui.dialog({
                    title: (bypass ? "Bypass the live override on " : "Restore the previous settings on ") + item.connector + "?",
                    message: "Only this connector will change. Startup settings stay in place. The display may go blank. " +
                        (bypass ? "The saved override will not be reapplied automatically." :
                            "Restoring the saved state can rescan modes. Check the picture afterwards."),
                    content, actions: [{label: "Cancel", value: null},
                        {label: bypass ? "Bypass and rescan" : returned ? "Verify previous settings" : "Restore previous settings",
                            id: "confirm-trial-recovery", value: "confirm", danger: true}],
                });
                if (choice !== "confirm" || !panel.open) return;
                submitted = true;
                const result = await post(route, {...request, confirm: true, review_sha256: plan.review_sha256});
                if (!correct(result) || result.dry_run !== false || result.recovery_verified !== true ||
                    !hash(result.edid_sha256) || !result.backup_path ||
                    result.override_sha256 !== plan.restore_override_sha256 ||
                    (!bypass && result.edid_sha256 !== plan.restore_edid_sha256)) {
                    throw new Error("The server did not verify the requested recovery.");
                }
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
                    unknown = true;
                    await synchronize(false);
                }
                render();
            }
        }

        function describe(trial) {
            const content = document.createDocumentFragment();
            const recover = ["kept", "rollback_failed"].includes(trial.state);
            const showSignal = signalStates.has(trial.state);
            if (recover && targets(trial).some(t => !t.recovery && t.recovery_preview_command)) {
                content.append(ui.node("p", "Review a recovery here or use the administrator command below. " +
                    "The preview checks the backup and current override without changing the display."));
            }
            for (const item of targets(trial)) {
                if (trial.targets) content.append(ui.node("h4", item.connector));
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
                if (item.sha256) content.append(ui.node("p", "EDID SHA-256 " + item.sha256, "workspace-digest"));
                if (item.backup_path) content.append(ui.node("p", "Recorded backup " + item.backup_path, "workspace-message"));
                if (item.emergency_baseline_replayed === true || (trial.emergency_baseline_replayed === true && !trial.targets)) {
                    const cli = api.workspace?.adminCli?.() ||
                        document.querySelector('meta[name="admin-cli"]')?.content || "edid-wizard";
                    content.append(ui.node(
                        "p",
                        `Baseline EDID remains in the override slot on ${item.connector} because clearing returned zero bytes. ` +
                        `After DDC recovers and before installing permanently, run: sudo ${cli} clear-override ${item.connector} --dry-run`,
                        "workspace-warning"
                    ));
                }
                if (item.recovery) {
                    const bypassed = item.recovery.action === "bypass";
                    content.append(ui.node("p", (bypassed ? "Live override bypassed" : "Previous settings restored") +
                        " on " + item.connector + ". Check the picture."));
                    if (bypassed) content.append(ui.node("p", "Bypass backup " + item.recovery.backup_path, "workspace-command"));
                } else if (recover && item.recovery_preview_command) {
                    const controls = ui.node("div", null, "modal-footer");
                    for (const operation of ["restore", "bypass"]) {
                        const label = operation === "bypass" ? "Review bypass" : "Review restore";
                        const button = ui.button(label, () => run(() => recoverTarget(trial.trial_id, item, operation)));
                        button.setAttribute("aria-label", label + " for " + item.connector);
                        controls.append(button);
                    }
                    content.append(controls, ui.node("code", item.recovery_preview_command, "workspace-command"));
                } else if (recover && !item.backup_path) {
                    content.append(ui.node("p", "No recovery backup was recorded for this display.", "workspace-warning"));
                }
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
                result.replaceChildren(ui.node("p", "Checked at " + new Date().toLocaleTimeString()),
                    ...data.observations.map((row, i) => comparison(row, expected[i])));
            } catch (error) {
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
            if (checkingDisabled) clearObservations();
            const ids = new Set(recent.map(t => t.trial_id));
            for (const [id, card] of cards) {
                if (!ids.has(id)) {
                    card.container.remove();
                    cards.delete(id);
                }
            }
            const shortcut = shortcutTarget();
            for (const trial of [...recent].reverse()) {
                const card = cardFor(trial.trial_id);
                if (!card.container.isConnected) {
                    if (syncErrorBox.isConnected) syncErrorBox.after(card.container);
                    else body.prepend(card.container);
                }
                const pending = awaitingDecision(trial);
                const name = trial.targets ? `all ${trial.targets.length} displays` : trial.connector;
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
                const key = JSON.stringify([trial.state, trial.revert_reason ?? null,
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
            if (action) return;
            if (recent.some(t => running.has(t.state))) {
                timer = window.setTimeout(() => run(() => synchronize(false)), 900);
            } else if (unknown && retryAttempts < 5) {
                const delay = Math.min(15000, 1500 * (2 ** retryAttempts));
                retryAttempts++;
                timer = window.setTimeout(() => run(() => synchronize(false)), delay);
            }
        }

        async function synchronize(show = false) {
            if (syncing || action) return;
            syncing = true;
            renderSyncError();
            const order = generation;
            try {
                const result = await request("/api/trials");
                if (order !== generation) return;
                if (!Array.isArray(result.trials) || !result.trials.every(valid)) {
                    throw new Error("Could not verify the state of the last display trial.");
                }
                recent = result.trials;
                unknown = false;
                lastSyncError = "";
                retryAttempts = 0;
                recordTrialStates(recent, false);
                render();
                flushSignalRefresh();
                if (show && recent.length) open();
            } catch (error) {
                if (order === generation) {
                    unknown = true;
                    lastSyncError = error?.message || "Could not check trial status.";
                    render();
                    notify(lastSyncError, "error");
                }
            } finally {
                syncing = false;
                renderSyncError();
                schedule();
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
                    (s.data.review.can_activate || s.data.review.replacement_id) &&
                    current.some(d => s.key === d.key && s.revision === d.revision &&
                        s.data.review.replacement_id === d.data.review.replacement_id &&
                        s.origin.connector === d.origin.connector && s.original_hex === d.original_hex &&
                        s.data.edid_hex === d.data.edid_hex))) {
                throw new Error("The display selection or drafts changed. Review the displays again.");
            }
        }

        async function bootOwners(sources, removals) {
            const bar = api.statusBar;
            if (!await bar.refresh() || bar.problem())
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

        async function reviewBootGroup(sources, displays, content, removals = []) {
            const route = "/api/persist-group";
            checkGroup(sources, removals);
            const previous_ids = await bootOwners(sources, removals);
            const replacing = Object.keys(previous_ids).length > 0;
            const mixed = removals.length > 0;
            const payload = replacing ? {displays, previous_ids} : {displays};
            if (mixed) payload.removals = removals.map(({connector, installation_id}) => ({connector, installation_id}));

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
                            !/^[a-f0-9]{32}$/.test(row.installation_id) || row.installation_id === previous_ids[connector] ||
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
            if (typeof review_sha256 !== "string" || !/^[a-f0-9]{64}$/.test(review_sha256))
                throw new Error("The server did not return a valid installation review.");
            const approvals = [];
            const approved = () => approvals.every(box => box.checked);
            function approval(verb, connector, id) {
                const label = ui.node("label", null, "workspace-draft-label");
                const box = ui.node("input");
                box.type = "checkbox";
                box.value = connector;
                approvals.push(box);
                box.addEventListener("change", () => { byId("confirm-group-boot").disabled = !approved(); });
                label.append(box, verb + " the systemd installation on " + connector + " ",
                    ui.node("code", id, "workspace-digest"));
                return label;
            }
            targetsFor(plan, false).forEach((row, i) => {
                const heading = content.children[i].firstElementChild;
                if (row.previous_installation_id) {
                    heading.after(approval("Replace", row.connector, row.previous_installation_id));
                } else if (replacing || mixed) {
                    heading.after(ui.node("p", "New systemd installation"));
                }
                const files = ui.node("ul", null, "guided-paths");
                for (const path of row.paths) files.append(ui.node("li", path));
                content.children[i].append(ui.node("h4", "Planned files"), files);
            });
            for (const record of removals) {
                const card = ui.node("section", null, "trial-card");
                card.append(ui.node("h3", record.connector), approval("Remove", record.connector, record.installation_id),
                    ui.node("p", record.pending_confirmation ? "Pending trial. Removal ends this trial." : "Installed"),
                    ui.node("p", "Backup " + record.backup_path, "workspace-command"));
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
            const latest = await bootOwners(sources, removals);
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
                summary.append(ui.node("h3", connector),
                    ui.node("p", "Installation ID " + installation_id, "workspace-digest"),
                    ui.node("p", "Backup " + backup_path, "workspace-command"),
                    matched ? ui.node("p", "Next-boot trial pending.") :
                        ui.node("p", "Refresh Installations to verify this record before restarting.", "workspace-warning"));
            }
            for (const {connector, installation_id, backup_path} of removals) {
                const absent = checked && !api.statusBar.owners().includes(connector);
                summary.append(ui.node("h3", connector),
                    ui.node("p", "Installation ID " + installation_id, "workspace-digest"),
                    ui.node("p", "Backup " + backup_path, "workspace-command"),
                    absent ? ui.node("p", "Startup override removed. The active display is unchanged.") :
                        ui.node("p", "Refresh Installations to verify removal before restarting.", "workspace-warning"));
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
            const stressWarnings = Array.isArray(data?.review?.stress_warnings)
                ? data.review.stress_warnings
                : (Array.isArray(data?.stress_warnings) ? data.stress_warnings : []);
            const filtered = stressWarnings.map(item => String(item ?? "").trim()).filter(Boolean);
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
            note.append(ui.node("p", "Existing override " + state + ". SHA-256"),
                ui.node("p", slot.override_sha256, "workspace-command"));
            if (!slot.replayable) note.append(ui.node("p",
                "Live trial unavailable. The driver may be unable to restore this override.", "workspace-warning"));
            return note;
        }

        async function reviewGroup(sources, removals = []) {
            checkGroup(sources, removals);
            const content = ui.node("div");
            const unsafePrior = sources.some(s => s.data.review.live_override?.replayable === false);
            const direct = !removals.length && !unsafePrior && sources.every(s => s.data.review.can_activate);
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
                block.append(ui.node("h3", connector), ui.comparison(data, diff));
                appendReviewWarnings(block, data);
                if (!removals.length && data.review.can_activate) block.append(overrideReview(data.review));
                comparisons.append(block);
                displays.push({connector, origin, original_hex, edid_hex, review_token});
            }
            if (removals.length) return reviewBootGroup(sources, displays, comparisons, removals);
            const choice = await ui.dialog({
                title: `Review ${sources.length} displays`, wide: true,
                message: direct ? "The trial requests one mode scan per display. Any screen may go blank. " +
                    "Keep the server running for timed recovery and check every picture before choosing Keep all. " +
                    "A next-boot trial has a separate installation review." :
                    unsafePrior ? "Check the existing overrides. A live trial requires a safe undo on every display." :
                    "An edit relies on a saved original. Only a next-boot replacement is available for this group.",
                content, actions: [{label: "Cancel", value: null},
                    {label: "Check next-boot trial", id: "check-group-boot", value: "boot"},
                    {label: "Start group trial", id: "start-group-trial", value: "write", danger: true, disabled: !direct}],
            });
            if (choice === "boot") return reviewBootGroup(sources, displays, comparisons);
            if (choice !== "write" || !direct) return;
            checkGroup(sources);
            try {
                await mutation("/api/write-group", {displays, confirm: true, timeout_seconds: durationSeconds()}, sources);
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

        async function start() {
            if (busy()) throw new Error("Resolve the current trial before testing another override.");
            const source = snapshot();
            const {payload, data} = await reviewDelivery();
            fresh(source);
            const connector = source.origin.connector;
            const content = ui.node("div");
            // Show the fresh server review bound to this one-time ticket.
            content.append(ui.renderReview(data));
            appendReviewWarnings(content, data);
            content.append(overrideReview(data.review));
            const blocked = data.review.live_override?.replayable === false;
            const durationSeconds = blocked ? null : duration(content, 15);
            const choice = await ui.dialog({
                title: `Test a live override on ${connector}?`,
                message: "The trial requests one mode scan. The screen may go blank. Keep rechecks the EDID without " +
                    "another scan. Leave this server running so it can try to restore the previous settings if time runs out.",
                content, actions: [{label: "Cancel", value: null},
                    {label: "Start trial", id: "start-display-trial", value: "write", danger: true, disabled: blocked}],
            });
            if (choice !== "write" || blocked) return;
            fresh(source);
            if (!readyForDevice() || hasPending()) throw new Error("The display changed. Read it again.");
            try {
                await mutation("/api/write", {...payload, connector, confirm: true, timeout_seconds: durationSeconds()}, source);
            } catch (error) {
                if (isPolkitCancelled(error)) {
                    showPolkitCancelled();
                    return;
                }
                if (typeof api.workspace?.reportError === "function") {
                    api.workspace.reportError(error, {action: "write", connector, allowExport: true});
                    return;
                }
                throw error;
            }
        }

        function init() {
            api.batch = Object.freeze({review: reviewGroup});
            document.body.append(panel);
            panel.addEventListener("close", clearObservations);
            document.addEventListener("keydown", undoWithKey);
            byId("mod-write-btn").addEventListener("click", () => run(start));
            statusButton.addEventListener("click", () => {
                retryAttempts = 0;
                if (recent.length || unknown) open();
                run(() => synchronize(true));
            });
            document.addEventListener("visibilitychange", () => {
                if (document.hidden) clearObservations();
                else {
                    retryAttempts = 0;
                    run(() => synchronize(false));
                }
            });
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
