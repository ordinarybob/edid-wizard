/* Recovery has its own inventory. A connector selection alone is never a hardware binding. */
(() => {
    "use strict";
    const app = window.EDIDWIZ = window.EDIDWIZ || {};
    const workspace = () => app.workspace;

    function validConnector(name) {
        if (typeof name !== "string") return false;
        const match = /^card(0|[1-9]\d{0,6})-[A-Za-z][A-Za-z-]{1,15}-([1-9]\d{0,9})$/.exec(name);
        return !!match && match[0] === name && +match[1] < 2 ** 20 && +match[2] < 2 ** 31;
    }

    const byId = id => document.getElementById(id);
    let strings = {};
    let records = new Map();
    let owners = [];
    let unavailable = "";
    let unavailableStatus = 0;
    let generation = 0;
    let fetching = false;
    let serverStopped = false;
    let activeRefreshPromise = null;
    let visibilityDebounceTimer = null;
    let deferredVisibilityRefresh = false;
    let lastRefreshAt = 0;
    let trialBusy = false;
    let trialUnknown = false;
    let trialActive = false;
    let trialActiveConnectors = [];
    let trialKeptConnectors = [];
    let trialSyncError = "";
    let lastTrialKey = "";
    let lastMarksNotice = "";
    let polkitVerifiedList = false;
    const polkitVerifiedConnectors = new Set();

    const isStopped = () => serverStopped || Boolean(document.body?.classList?.contains("server-stopped"));

    const methodLabels = {
        systemd: "Systemd startup service",
        udev: "Udev device rule",
        firmware: "Firmware at boot",
    };

    const fallbackHeadlines = {
        marked_for_removal: "Marked for removal",
        different_connector_selected: "Different display selected",
        invalidated: "Display binding expired",
    };

    const fallbackBodies = {
        marked_for_removal: "This display's saved installation is marked for removal in Saved copies. Undo the mark in Saved copies before testing or changing it.",
        different_connector_selected: "Another connector is selected in the header. Read that display or switch back to the open connector before testing or installing.",
        invalidated: "Read the intended connector again before testing or installing.",
    };

    const isAccessLimited = status =>
        Boolean(status && (status.state_label === "access_limited" || status.verification_access_limited === true));

    const validDigest = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);

    const knownDisplayLabels = new Set([
        "none", "rehearsal_pending", "pending_reboot", "trial_boot_active", "trial_boot_unverified",
        "oneshot_consumed", "active", "disconnected", "inactive", "reload_pending", "access_limited", "error",
    ]);

    function normalizeTrialState(detail) {
        const src = detail || {};
        const busy = Boolean(src.busy);
        if (src.unknown === undefined && src.active === undefined) {
            return {
                busy,
                unknown: false,
                active: busy,
                activeConnectors: [],
                keptConnectors: [],
                syncError: "",
            };
        }
        return {
            busy,
            unknown: Boolean(src.unknown),
            active: Boolean(src.active),
            activeConnectors: Array.isArray(src.active_connectors) ? src.active_connectors.slice().sort() : [],
            keptConnectors: Array.isArray(src.kept_connectors) ? src.kept_connectors.slice().sort() : [],
            syncError: typeof src.sync_error === "string" ? src.sync_error : "",
        };
    }

    function trialStateKey(state) {
        return JSON.stringify([
            state.busy,
            state.unknown,
            state.active,
            state.activeConnectors,
            state.keptConnectors,
            state.syncError,
        ]);
    }

    function applyTrialState(state) {
        trialBusy = state.busy;
        trialUnknown = state.unknown;
        trialActive = state.active;
        trialActiveConnectors = state.activeConnectors;
        trialKeptConnectors = state.keptConnectors;
        trialSyncError = state.syncError;
        lastTrialKey = trialStateKey(state);
    }

    function readyReason() {
        return typeof workspace().readyReason === "function" ? workspace().readyReason() : "";
    }

    function bound(snapshot) {
        if (!snapshot || !snapshot.origin?.connector) return null;
        const connector = snapshot.origin.connector;
        const ws = workspace();
        const isBound = typeof ws.isBound === "function" ? ws.isBound() : ws.readyForDevice();
        if (isBound) return connector;
        const why = readyReason();
        if (why === "marked_for_removal" || why === "marked" ||
            why === "trial_unknown" || why === "trial_active" || why === "trial_action") {
            return connector;
        }
        if ((trialActive || trialBusy) &&
            (!trialActiveConnectors.length || trialActiveConnectors.includes(connector)) &&
            why !== "different_connector_selected" && why !== "invalidated") {
            return connector;
        }
        return null;
    }

    function hasKeptTempOverride(connector) {
        if (!connector) return false;
        return trialKeptConnectors.includes(connector) || records.get(connector)?.temporary_override_active === true;
    }

    function temporaryOverrides() {
        const map = new Map();
        for (const [connector, record] of records.entries()) {
            if (record?.temporary_override_active === true) {
                map.set(connector, {
                    connector,
                    sha256: validDigest(record.temporary_override_sha256) ? record.temporary_override_sha256 : null,
                });
            }
        }
        for (const connector of trialKeptConnectors) {
            if (!map.has(connector)) {
                const rec = records.get(connector);
                map.set(connector, {
                    connector,
                    sha256: validDigest(rec?.temporary_override_sha256) ? rec.temporary_override_sha256 : null,
                });
            }
        }
        return [...map.values()].sort((a, b) => a.connector.localeCompare(b.connector));
    }

    function summarize(snapshot, target, status) {
        const loaded = snapshot?.data.edid_hex;
        const active = status?.effective_hex;
        const saved = status?.persisted_hex;
        const activeForTarget = trialActive && (!target || !trialActiveConnectors.length || trialActiveConnectors.includes(target));
        const why = readyReason();
        const displayLabel = typeof status?.display_state_label === "string" && knownDisplayLabels.has(status.display_state_label)
            ? status.display_state_label : "";
        let label = "none";
        if (activeForTarget) label = "display_trial";
        else if (snapshot && !snapshot.origin.connector) label = "file";
        else if (trialUnknown) label = "trials_unknown";
        else if (why === "marked_for_removal" || why === "marked" || (target && marks.has(target))) label = "marked_for_removal";
        else if (snapshot && !target) {
            if (why === "different_connector_selected") label = "different_connector_selected";
            else if (why === "invalidated") label = "invalidated";
            else label = "unbound";
        }
        else if (target && fetching) label = "checking";
        else if (target && !status) label = "status_fetch_failed";
        else if (status?.error) label = "status_fetch_failed";
        else if (isAccessLimited(status)) label = "access_limited";
        else if (status?.service_reload_id || displayLabel === "reload_pending") label = "service_reload_pending";
        else if (status?.issues?.length) label = "mismatch_needs_investigation";
        else if (status?.state_label === "oneshot_consumed" || displayLabel === "oneshot_consumed") label = "oneshot_consumed";
        else if (displayLabel && displayLabel !== "none" && displayLabel !== "active") label = displayLabel;
        else if (status?.pending_confirmation) label = verified(status) ? "trial_ready" : "trial_waiting";
        else if (status?.installation_id && saved !== loaded) label = "persisted_drifted_from_loaded";
        else if (status?.installation_id) label = verified(status)
            ? "active_matches_persisted" : "persisted_pending_reboot";
        else if (target && hasKeptTempOverride(target)) label = "temporary_override_active";
        else if (target) label = "loaded_only";
        let installation = target ? "Checking…" : "No bound display";
        if (status?.error || (status?.state_label === "access_limited" && !status?.installed_method)) installation = "Unavailable";
        else if (status?.installed_method) {
            const methodLabel = methodLabels[status.installed_method] || status.installed_method;
            installation = methodLabel + (status.pending_confirmation ? " · trial" : "");
        }
        else if (saved) installation = "Unverified file";
        else if (status) installation = status.issues?.length ? "Unverified" : (hasKeptTempOverride(target) ? "Temporary override" : "None found");
        const isPendingReboot = displayLabel === "pending_reboot" ||
            Boolean(status?.installation_id && status?.pending_confirmation && !status?.trial_boot_id && !status?.udev_oneshot && !verified(status));
        let live = target ? "Not verified" : "Not checked";
        if (isPendingReboot && !active) {
            live = "Original EDID (override pending reboot)";
        } else if (active) {
            if (verified(status)) live = "Installed bytes verified";
            else if (isPendingReboot && active === snapshot?.original_hex) live = "Original EDID (override pending reboot)";
            else if (active === loaded) live = "Matches browser copy";
            else if (active === snapshot?.original_hex) live = "Matches original read";
            else live = "Different EDID";
        } else if (status?.edid_read_error) {
            live = "EDID unreadable";
        }
        const parts = [];
        if (label === "status_fetch_failed" && status?.error) {
            parts.push(status.error);
        } else if (label === "trials_unknown") {
            if (trialSyncError) parts.push(trialSyncError);
            parts.push(strings?.trials_unknown?.body || "Could not verify whether a display trial is active. Use Recheck trials in the bottom bar to retry.");
        } else if (label === "access_limited") {
            const polkitReady = Boolean(workspace().getCapabilities?.()?.polkit_available === true);
            if (!status?.installation_id && polkitReady) {
                parts.push("Administrator verification is needed to inspect saved installations. Choose Verify with Polkit under Installations, or continue directly to test or install.");
            } else {
                const accessNote = Array.isArray(status?.access_notes) && status.access_notes.length
                    ? status.access_notes.join(" ") : "";
                if (accessNote) parts.push(accessNote);
                if (strings?.access_limited?.body) parts.push(strings.access_limited.body);
            }
        } else if (label === "mismatch_needs_investigation" && status?.issues?.length) {
            parts.push(status.issues.join(" "));
        } else if (label === "service_reload_pending") {
            parts.push(status?.issues?.length ? status.issues.join(" ") : (strings?.service_reload_pending?.body || "Previous files were restored. Retry service reload under Installations."));
        } else if (label === "temporary_override_active") {
            parts.push(strings?.temporary_override_active?.body ||
                "A temporary override is active and clears on reboot or unplug. Open Trial history or Display sources to inspect or undo it before installing permanently.");
            if (validDigest(status?.temporary_override_sha256)) {
                parts.push("SHA-256 " + status.temporary_override_sha256.slice(0, 12) + "…");
            }
        } else {
            parts.push(strings?.[label]?.body || fallbackBodies[label] ||
                (strings ? "Checking display and installation status…" :
                    "Installation descriptions are unavailable."));
        }
        if (status?.edid_read_error && !active) {
            parts.push(String(status.edid_read_error));
        }
        if (status?.last_recovery_event || (Array.isArray(status?.quarantined_trials) && status.quarantined_trials.length) ||
            (Array.isArray(status?.reboot_witnesses) && status.reboot_witnesses.length)) {
            parts.push("Recent automatic recovery event recorded; open Installations for details.");
        }
        if (unavailable && !(label === "access_limited" && unavailableStatus === 403)) {
            parts.push("Installations check failed: " + unavailable);
        }
        const body = parts.filter(Boolean).join(" ");
        return {label, installation, live, body};
    }

    function verified(status) {
        return Boolean(!status?.service_reload_id && !status?.verification_access_limited &&
            status?.state_label !== "access_limited" && status?.installation_id && status.apply_verified === true &&
            !status.issues?.length && status.persisted_hex && status.persisted_hex === status.effective_hex);
    }

    function render() {
        const current = workspace().snapshot();
        const connector = bound(current);
        const status = connector ? records.get(connector) : null;
        const revalidating = Boolean(fetching && connector && status);
        const summary = summarize(current, connector, status);
        const root = byId("persist-status-bar");
        const pending = Boolean(current && typeof workspace().hasPending === "function" && workspace().hasPending());
        const loaded = current
            ? (current.data.size_bytes + " bytes" +
                (current.data.review.changed ? " · edited" : "") +
                (pending ? " · pending edits" : ""))
            : "";
        byId("status-loaded").textContent = current
            ? (current.origin.connector || "File") + " · " + loaded : "No EDID open";
        byId("status-persisted").textContent = summary.installation;
        byId("status-active").textContent = summary.live;
        root.dataset.stateLabel = summary.label;
        root.dataset.polkitReady = workspace().getCapabilities?.()?.polkit_available === true ? "true" : "false";
        const headline = strings?.[summary.label]?.headline || fallbackHeadlines[summary.label] || "Display status";
        byId("status-summary-headline").textContent = revalidating ? headline + " · Refreshing…" : headline;
        byId("status-summary-body").textContent = summary.body;
        const waiting = owners.filter(name => {
            const record = records.get(name);
            return record?.transaction_pending || record?.service_reload_id || record?.pending_confirmation ||
                record?.error || record?.issues?.length;
        }).length;
        byId("status-manage-btn").textContent = waiting ? waiting + " pending · Manage" :
            (owners.length ? "Installations (" + owners.length + ")" : "Installations");
        document.dispatchEvent(new CustomEvent("edid-installations-change"));
    }

    function validateStatusPayload(status, connector) {
        if (status.connector !== connector || !Array.isArray(status.issues) ||
            typeof status.apply_verified !== "boolean" || !("installation_id" in status) ||
            (status.service_reload_id != null && (typeof status.service_reload_id !== "string" ||
                !/^[0-9a-f]{64}$/.test(status.service_reload_id))) ||
            (status.installation_id !== null && (!/^[0-9a-f]{32}$/.test(status.installation_id) ||
                !["systemd", "udev", "firmware"].includes(status.installed_method) ||
                typeof status.pending_confirmation !== "boolean"))) {
            throw new Error("The server did not return a valid status for this connector.");
        }
        return status;
    }

    async function statusFor(connector, loaded) {
        const input = loaded ? {connector, loaded_hex: loaded} : {connector};
        try {
            const status = await workspace().request("/api/persist-status", {method: "POST", body: JSON.stringify(input)});
            return validateStatusPayload(status, connector);
        } catch (error) {
            return {connector, error: error.message || "The display status is unavailable."};
        }
    }

    function validateStatusEntry(raw, connector) {
        if (!raw || typeof raw !== "object") {
            return {connector, error: "The display status is unavailable."};
        }
        if (typeof raw.error === "string" && raw.error) {
            return {connector, error: raw.error};
        }
        try {
            return validateStatusPayload(raw, connector);
        } catch (error) {
            return {connector, error: error.message || "The display status is unavailable."};
        }
    }

    function verifyWithPolkit(connector = null) {
        if (isStopped()) return Promise.resolve(null);
        const epoch = ++generation;
        const verifyList = Boolean(unavailable && unavailableStatus === 403);
        const target = connector && validConnector(connector) ? connector : null;
        fetching = true;
        render();
        const promise = (async () => {
            let discovered = null;
            if (verifyList) {
                const result = await workspace().request("/api/installations/verify", {
                    method: "POST",
                    body: JSON.stringify({}),
                });
                if (!Array.isArray(result?.connectors) || !result.connectors.every(validConnector)) {
                    throw new Error("Invalid installation list.");
                }
                discovered = result.connectors;
                if (epoch === generation && !isStopped()) {
                    polkitVerifiedList = true;
                    owners = Array.from(new Set(discovered)).sort();
                    unavailable = "";
                    unavailableStatus = 0;
                }
            }
            let verifiedStatus = null;
            if (target) {
                const current = workspace().snapshot();
                const loaded = current && current.origin?.connector === target ? current.data.edid_hex : null;
                const input = loaded ? {connector: target, loaded_hex: loaded, elevate: true} :
                    {connector: target, elevate: true};
                const status = await workspace().request("/api/persist-status", {
                    method: "POST",
                    body: JSON.stringify(input),
                });
                verifiedStatus = validateStatusPayload(status, target);
                if (epoch === generation && !isStopped()) {
                    polkitVerifiedConnectors.add(target);
                    records.set(target, verifiedStatus);
                    if ((verifiedStatus.transaction_pending || verifiedStatus.service_reload_id ||
                        verifiedStatus.installation_id) && !owners.includes(target)) {
                        owners = Array.from(new Set([...owners, target])).sort();
                    }
                }
            }
            if (discovered && epoch === generation && !isStopped()) {
                for (const name of discovered) {
                    if (name !== target && (!records.has(name) || records.get(name)?.error)) {
                        const item = await statusFor(name);
                        if (epoch !== generation || isStopped()) break;
                        records.set(name, item);
                    }
                }
            }
            return verifiedStatus;
        })().finally(() => {
            if (activeRefreshPromise === promise) activeRefreshPromise = null;
            if (epoch === generation && !isStopped()) {
                fetching = false;
                render();
            }
        });
        activeRefreshPromise = promise;
        return promise;
    }

    // The installation ID, not a connector name alone, defines a removal in this tab.
    const marks = new Map();

    function marked() {
        return [...marks.keys()].sort().map(name => records.get(name));
    }

    function canMark(record) {
        if (fetching || unavailable || !record?.installation_id || !record.backup_path ||
            record.error || record.transaction_pending || record.service_reload_id ||
            !owners.includes(record.connector)) return false;
        if (!marks.size || marks.has(record.connector)) return true;
        return record.installed_method === "systemd" && !record.group_recovery_path &&
            marked().every(item => item.installed_method === "systemd" && !item.group_recovery_path);
    }

    function marksChanged(fromUser = true) {
        if (fromUser) lastMarksNotice = "";
        document.dispatchEvent(new CustomEvent("edid-removal-change"));
        render();
    }

    function mark(connector, installationId, selected) {
        if (app.recovery?.busy?.()) return false;
        const record = records.get(connector);
        if (selected) {
            if (!canMark(record) || record.installation_id !== installationId) return false;
            marks.set(connector, installationId);
        } else {
            if (!marks.has(connector) || marks.get(connector) !== installationId) return false;
            marks.delete(connector);
        }
        marksChanged();
        return true;
    }

    function clearMarks() {
        if (!marks.size) return;
        marks.clear();
        marksChanged();
    }

    function refresh({passive = false} = {}) {
        if (isStopped()) return Promise.resolve(false);
        deferredVisibilityRefresh = false;
        const epoch = ++generation;
        const current = workspace().snapshot();
        const connector = bound(current);
        lastRefreshAt = Date.now();
        fetching = true;
        render();

        const promise = (async () => {
            const latest = new Map();
            let names;
            let problem = "";
            let problemCode = 0;
            try {
                const payload = connector
                    ? (current?.data?.edid_hex ? {connector, loaded_hex: current.data.edid_hex} : {connector})
                    : {};
                const result = await workspace().request("/api/installations/status", {
                    method: "POST",
                    body: JSON.stringify(payload),
                });
                if (epoch !== generation || isStopped()) return false;
                if (result?.list_error) {
                    const errCode = Number.isInteger(result.list_status) ? result.list_status : 0;
                    if (passive && errCode === 403 && polkitVerifiedList) {
                        names = owners;
                        problem = "";
                        problemCode = 0;
                    } else {
                        problem = typeof result.list_error === "string"
                            ? result.list_error
                            : "Could not check saved installations.";
                        problemCode = errCode;
                        names = Array.isArray(result.connectors) && result.connectors.length && result.connectors.every(validConnector)
                            ? result.connectors
                            : owners;
                    }
                } else {
                    if (!Array.isArray(result?.connectors) || !result.connectors.every(validConnector)) {
                        throw new Error("Invalid installation list.");
                    }
                    names = result.connectors;
                }
                const statusMap = result?.statuses && typeof result.statuses === "object" ? result.statuses : {};
                for (const name of names) {
                    const incoming = validateStatusEntry(statusMap[name], name);
                    const prior = records.get(name);
                    if (passive && polkitVerifiedConnectors.has(name) && prior && !prior.error && !isAccessLimited(prior) &&
                        (incoming.error || isAccessLimited(incoming))) {
                        latest.set(name, prior);
                    } else {
                        latest.set(name, incoming);
                    }
                }
                if (connector && !latest.has(connector)) {
                    const incoming = validateStatusEntry(statusMap[connector], connector);
                    const prior = records.get(connector);
                    if (passive && polkitVerifiedConnectors.has(connector) && prior && !prior.error && !isAccessLimited(prior) &&
                        (incoming.error || isAccessLimited(incoming))) {
                        latest.set(connector, prior);
                    } else {
                        latest.set(connector, incoming);
                    }
                }
            } catch (error) {
                if (epoch !== generation || isStopped()) return false;
                if (passive && error?.status === 403 && polkitVerifiedList) {
                    names = owners;
                    problem = "";
                    problemCode = 0;
                    for (const name of names) {
                        const prior = records.get(name);
                        if (prior) latest.set(name, prior);
                    }
                } else {
                    names = owners;
                    problem = error?.message || "Could not check saved installations.";
                    problemCode = error?.status || 0;
                    if (connector) {
                        const prior = records.get(connector);
                        if (passive && polkitVerifiedConnectors.has(connector) && prior && !prior.error && !isAccessLimited(prior)) {
                            latest.set(connector, prior);
                        } else {
                            latest.set(connector, {connector, error: problem});
                        }
                    }
                }
            }
            if (epoch !== generation || isStopped()) return false;
            const selected = connector ? latest.get(connector) : null;
            if (connector && selected && (selected.transaction_pending || selected.service_reload_id || selected.installation_id)
                && !names.includes(connector)) {
                names = [...names, connector];
            }
            owners = Array.from(new Set(names)).sort();
            records = latest;
            unavailable = problem;
            unavailableStatus = problemCode;
            fetching = false;
            // A partial set would silently change what a batch action means. Drop the whole selection on drift.
            if ([...marks].some(([name, id]) => {
                const record = latest.get(name);
                return !canMark(record) || record.installation_id !== id ||
                    (marks.size > 1 && (record.installed_method !== "systemd" || record.group_recovery_path));
            })) {
                const notice = "The installations changed or could not be verified. Removal marks were cleared.";
                lastMarksNotice = notice;
                marks.clear();
                marksChanged(false);
                const groupNotice = byId("guided-remove-group-notice");
                if (groupNotice) groupNotice.textContent = notice;
                workspace().notify(notice, "warning");
            } else render();
            return true;
        })().finally(() => {
            lastRefreshAt = Date.now();
            if (activeRefreshPromise === promise) activeRefreshPromise = null;
        });

        activeRefreshPromise = promise;
        return promise;
    }

    function waitForRefresh(timeoutMs = 2500) {
        const pending = activeRefreshPromise;
        if (!pending) return Promise.resolve(true);
        const ms = Number.isFinite(Number(timeoutMs)) && Number(timeoutMs) >= 0 ? Number(timeoutMs) : 2500;
        return new Promise(resolve => {
            let settled = false;
            const timer = setTimeout(() => {
                if (settled) return;
                settled = true;
                resolve(false);
            }, ms);
            Promise.resolve(pending).then(
                result => {
                    if (settled) return;
                    settled = true;
                    clearTimeout(timer);
                    resolve(result);
                },
                () => {
                    if (settled) return;
                    settled = true;
                    clearTimeout(timer);
                    resolve(false);
                }
            );
        });
    }

    function removalInventory() {
        const saved = owners.map(name => records.get(name));
        const journal = saved.find(r => r?.group_recovery_path)?.group_recovery_path || "";
        // A recovery rehearsal has no installation backup, even if its status reads "incomplete".
        const managed = unavailable ? [] : saved.filter(record =>
            record?.installed_method === "systemd" && record.installation_id && record.backup_path &&
            !record.error && !record.service_reload_id);
        return {owners: managed, journal};
    }

    app.statusBar = Object.freeze({
        removalInventory, marked, canMark, mark, clearMarks,
        isMarked: connector => marks.has(connector),
        validConnector,
        statusFor,
        refresh,
        waitForRefresh,
        verifyWithPolkit,
        verified,
        temporaryOverrides,
        hasKeptTempOverride,
        marksNotice: () => lastMarksNotice,
        owners: () => owners.slice(),
        status: connector => records.get(connector) || null,
        problem: () => unavailable,
        problemStatus: () => unavailableStatus,
        loading: () => fetching,
    });

    function isVisibilityRefreshDeferred() {
        return Boolean(app.recovery?.busy?.() || document.querySelector("dialog[open]"));
    }

    function flushDeferredVisibilityRefresh() {
        if (!deferredVisibilityRefresh || isStopped() || fetching) return;
        if (isVisibilityRefreshDeferred()) return;
        deferredVisibilityRefresh = false;
        refresh({passive: true});
    }

    function onDialogClose(event) {
        if (event.target?.tagName === "DIALOG") flushDeferredVisibilityRefresh();
    }

    function onVisibilityChange() {
        if (isStopped() || document.visibilityState !== "visible" || fetching) return;
        if (isVisibilityRefreshDeferred()) {
            deferredVisibilityRefresh = true;
            return;
        }
        const elapsed = Date.now() - lastRefreshAt;
        if (elapsed >= 1500) {
            refresh({passive: true});
            return;
        }
        if (visibilityDebounceTimer !== null) return;
        visibilityDebounceTimer = setTimeout(() => {
            visibilityDebounceTimer = null;
            if (isStopped() || document.visibilityState !== "visible" || fetching) return;
            if (isVisibilityRefreshDeferred()) {
                deferredVisibilityRefresh = true;
                return;
            }
            if (Date.now() - lastRefreshAt >= 1500) refresh({passive: true});
        }, 1500 - elapsed);
    }

    function onServerStopped() {
        serverStopped = true;
        deferredVisibilityRefresh = false;
        if (visibilityDebounceTimer !== null) {
            clearTimeout(visibilityDebounceTimer);
            visibilityDebounceTimer = null;
        }
        document.removeEventListener("visibilitychange", onVisibilityChange);
        document.removeEventListener("close", onDialogClose, true);
        document.removeEventListener("edid-guided-change", flushDeferredVisibilityRefresh);
        generation++;
        fetching = false;
        activeRefreshPromise = null;
    }

    function setup() {
        fetch("/static/strings.json", {credentials: "same-origin"})
            .then(response => response.json()).then(data => { strings = data; if (!isStopped()) render(); })
            .catch(() => {
                strings = null;
                if (!isStopped()) render();
            });
        document.addEventListener("edid-server-stopped", onServerStopped);
        document.addEventListener("edid-workspace-change", () => {
            if (isStopped()) return;
            if (["no_source", "loading", "different_connector_selected"].includes(readyReason())) render();
            else refresh();
        });
        document.addEventListener("edid-workspace-input", () => {
            if (!isStopped()) render();
        });
        document.addEventListener("edid-trial-change", event => {
            if (isStopped()) return;
            const next = normalizeTrialState(event?.detail);
            if (trialStateKey(next) === lastTrialKey) return;
            applyTrialState(next);
            refresh();
        });
        document.addEventListener("edid-capabilities-change", () => {
            if (!isStopped()) render();
        });
        document.addEventListener("visibilitychange", onVisibilityChange);
        document.addEventListener("close", onDialogClose, true);
        document.addEventListener("edid-guided-change", flushDeferredVisibilityRefresh);
        const initialTrial = typeof workspace().trialStatus === "function" ? workspace().trialStatus() : null;
        applyTrialState(normalizeTrialState(initialTrial));
        refresh();
    }
    document.addEventListener("DOMContentLoaded", setup, {once: true});
})();
