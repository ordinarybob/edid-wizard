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
    let trialBusy = false;
    let lastSignalConnector = null;

    const isAccessLimited = status =>
        Boolean(status && (status.state_label === "access_limited" || status.verification_access_limited === true));

    function notifySignal(connector, force = false) {
        const target = connector || null;
        if (!target && trialBusy && lastSignalConnector &&
            workspace().snapshot()?.origin?.connector === lastSignalConnector) {
            return;
        }
        if (!force && target === lastSignalConnector) return;
        if (force && !target && lastSignalConnector === null) return;
        lastSignalConnector = target;
        try {
            const pending = window.EDIDWIZ?.signal?.refresh?.(target);
            if (pending && typeof pending.catch === "function") pending.catch(() => {});
        } catch (_) { /* Best-effort signal strip refresh. */ }
    }

    function bound(snapshot) {
        return snapshot && workspace().readyForDevice() ? snapshot.origin.connector : null;
    }

    function summarize(snapshot, target, status) {
        const loaded = snapshot?.data.edid_hex;
        const active = status?.effective_hex;
        const saved = status?.persisted_hex;
        let label = "none";
        if (snapshot && !snapshot.origin.connector) label = "file";
        else if (trialBusy) label = "display_trial";
        else if (snapshot && !target) label = "unbound";
        else if (target && !status) label = fetching ? "checking" : "status_fetch_failed";
        else if (status?.error) label = "status_fetch_failed";
        else if (isAccessLimited(status)) label = "access_limited";
        else if (status?.service_reload_id || status?.issues?.length) label = "mismatch_needs_investigation";
        else if (status?.state_label === "oneshot_consumed") label = "oneshot_consumed";
        else if (status?.pending_confirmation) label = verified(status) ? "trial_ready" : "trial_waiting";
        else if (status?.installation_id && saved !== loaded) label = "persisted_drifted_from_loaded";
        else if (status?.installation_id) label = verified(status)
            ? "active_matches_persisted" : "persisted_pending_reboot";
        else if (target) label = "loaded_only";
        let installation = target ? "Checking…" : "No bound display";
        if (status?.error || (status?.state_label === "access_limited" && !status?.installed_method)) installation = "Unavailable";
        else if (status?.installed_method) installation = status.installed_method + (status.pending_confirmation ? " · trial" : "");
        else if (saved) installation = "Unverified file";
        else if (status) installation = status.issues?.length ? "Unverified" : "None found";
        let live = target ? "Not verified" : "Not checked";
        if (active) {
            if (verified(status)) live = "Installed bytes verified";
            else if (active === loaded) live = "Matches browser copy";
            else if (active === snapshot?.original_hex) live = "Matches original read";
            else live = "Different EDID";
        }
        const accessNote = label === "access_limited" && Array.isArray(status?.access_notes) && status.access_notes.length
            ? status.access_notes.join(" ") : "";
        const issue = label === "mismatch_needs_investigation" && !status.installation_id &&
            !status.service_reload_id && status.issues?.join(" ");
        const body = issue || (accessNote ? accessNote + (strings?.access_limited?.body ? " " + strings.access_limited.body : "") : "") ||
            strings?.[label]?.body || (strings ? "Checking display and installation status…" :
            "Installation descriptions are unavailable.");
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
        const status = connector && !fetching ? records.get(connector) : null;
        const summary = summarize(current, connector, status);
        const root = byId("persist-status-bar");
        const loaded = current ? (current.data.size_bytes + " bytes" + (current.data.review.changed ? " · edited" : "")) : "";
        byId("status-loaded").textContent = current
            ? (current.origin.connector || "File") + " · " + loaded : "No EDID open";
        byId("status-persisted").textContent = summary.installation;
        byId("status-active").textContent = summary.live;
        root.dataset.stateLabel = summary.label;
        byId("status-summary-headline").textContent = strings?.[summary.label]?.headline || "Display status";
        byId("status-summary-body").textContent = summary.body;
        const waiting = owners.filter(name => {
            const record = records.get(name);
            return record?.transaction_pending || record?.service_reload_id || record?.pending_confirmation;
        }).length;
        byId("status-manage-btn").textContent = waiting ? waiting + " pending · Manage" :
            (owners.length ? "Installations (" + owners.length + ")" : "Installations");
        notifySignal(connector);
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

    async function verifyWithPolkit(connector = null) {
        const epoch = ++generation;
        const verifyList = Boolean(unavailable && unavailableStatus === 403);
        const target = connector && validConnector(connector) ? connector : null;
        fetching = true;
        render();
        try {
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
                if (epoch === generation) {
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
                if (epoch === generation) {
                    records.set(target, verifiedStatus);
                    if ((verifiedStatus.transaction_pending || verifiedStatus.service_reload_id ||
                        verifiedStatus.installation_id) && !owners.includes(target)) {
                        owners = Array.from(new Set([...owners, target])).sort();
                    }
                }
            }
            if (discovered && epoch === generation) {
                for (const name of discovered) {
                    if (name !== target && !records.has(name)) {
                        const item = await statusFor(name);
                        if (epoch !== generation) break;
                        records.set(name, item);
                    }
                }
            }
            return verifiedStatus;
        } finally {
            if (epoch === generation) {
                fetching = false;
                render();
            }
        }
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

    function marksChanged() {
        document.dispatchEvent(new CustomEvent("edid-removal-change"));
        render();
    }

    function mark(connector, installationId, selected) {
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

    async function refresh() {
        const epoch = ++generation;
        const current = workspace().snapshot();
        const connector = bound(current);
        const latest = new Map();
        const connectorChanged = connector !== lastSignalConnector;
        fetching = true;
        render();
        // A directory error must not suppress live status for a readable display.
        const display = connector ? statusFor(connector, current.data.edid_hex) : null;
        let names;
        let problem = "";
        let problemCode = 0;
        try {
            const result = await workspace().request("/api/installations");
            if (!Array.isArray(result.connectors) || !result.connectors.every(validConnector)) {
                throw new Error("Invalid installation list.");
            }
            names = result.connectors;
        } catch (error) {
            names = owners;
            problem = error.message || "Could not check saved installations.";
            problemCode = error?.status || 0;
        }
        if (connector) latest.set(connector, await display);
        if (epoch !== generation) return false;
        // Keep expensive backend probes sequential, and abandon obsolete requests.
        for (const name of names) {
            if (name !== connector) latest.set(name, await statusFor(name));
            if (epoch !== generation) return false;
        }
        const selected = latest.get(connector);
        if (connector && (selected.transaction_pending || selected.service_reload_id || selected.installation_id)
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
            clearMarks();
            workspace().notify("The installations changed or could not be verified. Removal marks were cleared.", "warning");
        } else render();
        const activeConnector = bound(workspace().snapshot());
        if (activeConnector && (!connectorChanged || activeConnector !== connector)) {
            notifySignal(activeConnector, true);
        }
        return true;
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
        verifyWithPolkit,
        verified,
        owners: () => owners.slice(),
        status: connector => records.get(connector) || null,
        problem: () => unavailable,
        problemStatus: () => unavailableStatus,
        loading: () => fetching,
    });

    function setup() {
        fetch("/static/strings.json", {credentials: "same-origin"})
            .then(response => response.json()).then(data => { strings = data; render(); })
            .catch(() => {
                strings = null;
                render();
            });
        document.addEventListener("edid-workspace-change", refresh);
        document.addEventListener("edid-trial-change", event => {
            trialBusy = event.detail.busy;
            refresh();
        });
        document.addEventListener("visibilitychange", () => {
            if (document.visibilityState === "visible" && !fetching) refresh();
        });
        refresh();
    }
    document.addEventListener("DOMContentLoaded", setup, {once: true});
})();
