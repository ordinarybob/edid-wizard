/* In-session display trial scorecard. Kept strictly in memory so closing the tab clears EDIDs. */
(() => {
    "use strict";

    const api = window.EDIDWIZ = window.EDIDWIZ || {};
    const MAX_ENTRIES = 50;
    const DIALOG_ID = "probe-log-dialog";
    const TITLE_ID = "probe-log-title";
    const BADGE_IDS = ["probe-log-btn", "more-probe-log-btn"];
    const ENTRY_FIELDS = [
        "trial_id",
        "label",
        "connector",
        "state",
        "signal_summary",
        "link_summary",
        "dsc",
        "edid_hex",
        "original_hex",
        "edid_sha256",
        "original_sha256",
        "diff_summary",
        "timestamp",
        "mode_switch",
    ];
    const OUTCOME_LABELS = {
        kept: {text: "Kept", cls: "status-badge badge-match"},
        reverted: {text: "Reverted", cls: "status-badge badge-warn"},
        pending: {text: "Pending", cls: "status-badge"},
        starting: {text: "Starting", cls: "status-badge"},
        keeping: {text: "Keeping", cls: "status-badge"},
        reverting: {text: "Reverting", cls: "status-badge"},
        failed: {text: "Failed", cls: "status-badge badge-error"},
        rollback_failed: {text: "Rollback failed", cls: "status-badge badge-error"},
    };

    const records = [];
    let nextSeq = 1;
    let clearVersion = 0;
    let dialogEl = null;
    let tbodyEl = null;
    let alertEl = null;
    let exportBtnEl = null;
    let clearBtnEl = null;
    let closeBtnEl = null;
    let returnTo = null;
    let loadingCandidate = false;
    let confirmingClear = false;
    let inlineConfirmClear = false;

    function node(tag, text, className) {
        const el = document.createElement(tag);
        if (text !== undefined && text !== null) el.textContent = String(text);
        if (className) el.className = className;
        return el;
    }

    function button(text, onClick, className = "mod-btn") {
        const el = node("button", text, className);
        el.type = "button";
        el.addEventListener("click", onClick);
        return el;
    }

    function hasValue(value) {
        return value !== undefined && value !== null && value !== "";
    }

    function isWorkspaceBusy() {
        return Boolean(window.EDIDWIZ.workspace?.trialStatus?.()?.busy);
    }

    function setDialogAlert(message) {
        if (!alertEl) return;
        const text = typeof message === "string" ? message.trim() : "";
        alertEl.textContent = text;
        alertEl.hidden = !text;
    }

    function hexToBytes(hex) {
        if (typeof hex !== "string") return null;
        const clean = hex.trim();
        if (!clean || (clean.length & 1) !== 0 || !/^[0-9a-fA-F]+$/.test(clean)) return null;
        const out = new Uint8Array(clean.length / 2);
        for (let i = 0; i < out.length; i++) {
            out[i] = parseInt(clean.slice(i * 2, i * 2 + 2), 16);
        }
        return out;
    }

    function digestSha256Hex(hex) {
        const subtle = window.crypto?.subtle;
        if (!subtle || typeof subtle.digest !== "function") return null;
        const bytes = hexToBytes(hex);
        if (!bytes) return null;
        try {
            return subtle.digest("SHA-256", bytes).then(buffer => {
                const view = new Uint8Array(buffer);
                let out = "";
                for (let i = 0; i < view.length; i++) {
                    out += view[i].toString(16).padStart(2, "0");
                }
                return out;
            }).catch(() => null);
        } catch (_) {
            return null;
        }
    }

    function ensureRecordHashes(item) {
        if (!item || !item.data) return;
        const entry = item.data;
        const pending = [];

        if (typeof entry.edid_hex === "string" && entry.edid_hex.trim()) {
            const hex = entry.edid_hex.trim();
            if (!hasValue(entry.edid_sha256) && item.edidHexHashed !== hex) {
                item.edidHexHashed = hex;
                const promise = digestSha256Hex(hex);
                if (promise) {
                    const tracked = promise.then(hash => {
                        if (hash && item.data.edid_hex?.trim() === hex && !hasValue(item.data.edid_sha256)) {
                            item.data.edid_sha256 = hash;
                        }
                    });
                    pending.push(tracked);
                }
            }
        }

        if (typeof entry.original_hex === "string" && entry.original_hex.trim()) {
            const hex = entry.original_hex.trim();
            if (!hasValue(entry.original_sha256) && item.origHexHashed !== hex) {
                item.origHexHashed = hex;
                const promise = digestSha256Hex(hex);
                if (promise) {
                    const tracked = promise.then(hash => {
                        if (hash && item.data.original_hex?.trim() === hex && !hasValue(item.data.original_sha256)) {
                            item.data.original_sha256 = hash;
                        }
                    });
                    pending.push(tracked);
                }
            }
        }

        if (pending.length) {
            const allPending = item.pendingHashes ? [item.pendingHashes, ...pending] : pending;
            const batch = Promise.all(allPending).finally(() => {
                if (item.pendingHashes === batch) item.pendingHashes = null;
            });
            item.pendingHashes = batch;
        }
    }

    function normalizeEntry(raw, previous = null) {
        const base = previous ? {...previous} : {};
        const prevEdidHex = previous?.edid_hex ?? null;
        const prevOriginalHex = previous?.original_hex ?? null;
        for (const key of ENTRY_FIELDS) {
            if (Object.hasOwn(raw, key) && hasValue(raw[key])) {
                base[key] = raw[key];
            } else if (!Object.hasOwn(base, key)) {
                base[key] = null;
            }
        }
        if (hasValue(raw.edid_hex) && raw.edid_hex !== prevEdidHex && !hasValue(raw.edid_sha256)) {
            base.edid_sha256 = null;
        }
        if (hasValue(raw.original_hex) && raw.original_hex !== prevOriginalHex && !hasValue(raw.original_sha256)) {
            base.original_sha256 = null;
        }
        if (!hasValue(base.edid_sha256) && typeof raw.sha256 === "string" && /^[0-9a-fA-F]{64}$/.test(raw.sha256.trim())) {
            base.edid_sha256 = raw.sha256.trim().toLowerCase();
        }
        if (!hasValue(base.timestamp)) {
            base.timestamp = new Date().toISOString();
        }
        return base;
    }

    function syncBadges() {
        const label = records.length > 0 ? "Probe log (" + records.length + ")" : "Probe log";
        for (const id of BADGE_IDS) {
            const el = document.getElementById(id);
            if (el) el.textContent = label;
        }
    }

    function formatTimestamp(value) {
        if (!value) return "";
        const date = new Date(value);
        if (Number.isNaN(date.getTime())) return String(value);
        return date.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"});
    }

    function formatLinkAndDsc(entry) {
        const parts = [];
        if (hasValue(entry.link_summary)) parts.push(String(entry.link_summary));
        if (entry.dsc === true) parts.push("DSC on");
        else if (entry.dsc === false) parts.push("DSC off");
        else if (typeof entry.dsc === "string" && entry.dsc.trim()) parts.push(entry.dsc.trim());
        return parts.length ? parts.join(" \u00b7 ") : "Not reported";
    }

    function outcomeInfo(state) {
        const stateKey = typeof state === "string" ? state.toLowerCase() : "";
        return Object.hasOwn(OUTCOME_LABELS, stateKey)
            ? OUTCOME_LABELS[stateKey]
            : {text: state ? String(state) : "Unknown", cls: "status-badge"};
    }

    function restoreFocus(target) {
        if (!target || !target.isConnected || target === document.body || dialogEl?.contains(target)) {
            return;
        }
        const ownerMenu = typeof target.closest === "function" ? target.closest("details") : null;
        let focusTarget = (ownerMenu && !ownerMenu.open) ? ownerMenu.querySelector("summary") : target;
        if (!focusTarget || !focusTarget.isConnected || focusTarget.disabled) return;
        if (focusTarget.hidden || focusTarget.closest?.("[hidden]")) return;
        if (typeof focusTarget.getClientRects === "function" && focusTarget.getClientRects().length === 0) {
            const fallbackMenu = focusTarget.closest?.("details");
            const summary = fallbackMenu?.querySelector?.("summary");
            if (summary && summary.isConnected && summary.getClientRects().length > 0) {
                focusTarget = summary;
            } else {
                return;
            }
        }
        try {
            focusTarget.focus({preventScroll: true});
        } catch (_) {
            try { focusTarget.focus(); } catch (_) { /* Ignore focus errors. */ }
        }
    }

    function setInlineConfirmClear(active) {
        inlineConfirmClear = Boolean(active) && records.length > 0;
        if (!clearBtnEl) return;
        if (inlineConfirmClear) {
            clearBtnEl.textContent = "Confirm clear";
            clearBtnEl.className = "mod-btn mod-btn-danger";
            clearBtnEl.title = "Click again to permanently clear all recorded probe trials from this tab.";
        } else {
            clearBtnEl.textContent = "Clear log";
            clearBtnEl.className = records.length > 0 ? "mod-btn mod-btn-danger" : "mod-btn mod-btn-secondary";
            clearBtnEl.title = records.length > 0
                ? "Clear all recorded probe trials and captured in-memory EDID copies from this tab."
                : "No probe trials to clear.";
        }
    }

    function onDialogClosed() {
        setInlineConfirmClear(false);
        setDialogAlert("");
        const target = returnTo;
        returnTo = null;
        restoreFocus(target);
    }

    function closeDialog() {
        if (!dialogEl) return;
        if (typeof dialogEl.close === "function" && dialogEl.open) {
            dialogEl.close();
        } else if (dialogEl.hasAttribute("open")) {
            dialogEl.removeAttribute("open");
            onDialogClosed();
        }
    }

    function syncLoadButtons() {
        if (!tbodyEl) return;
        const busy = isWorkspaceBusy() || loadingCandidate;
        for (const btn of tbodyEl.querySelectorAll(".probe-log-load-btn")) {
            const hasEdid = btn.dataset.hasEdid === "true";
            btn.disabled = !hasEdid || busy;
            btn.title = !hasEdid
                ? "No EDID copy was captured for this trial."
                : busy
                    ? "Wait for the current display action to finish before loading a probe copy."
                    : "Load this candidate EDID into the editor for testing or installation.";
        }
    }

    function handleLoadResult(outcome) {
        if (outcome === false || outcome == null) return false;
        if (typeof outcome === "object") {
            if (outcome.loaded === false) return false;
            closeDialog();
            const mode = outcome.mode;
            if (mode === "offline") {
                window.EDIDWIZ.workspace?.notify?.(
                    "Loaded probe candidate copy as an offline file (export only).",
                    "info"
                );
            } else if (mode === "unbound" || outcome.rebound === false || outcome.warningPreserved === true) {
                window.EDIDWIZ.workspace?.notify?.(
                    "Loaded probe candidate copy into editor.",
                    "info",
                    {preserveAlert: true}
                );
            } else {
                window.EDIDWIZ.workspace?.notify?.("Loaded probe candidate copy into editor.", "info");
            }
            return true;
        }
        closeDialog();
        window.EDIDWIZ.workspace?.notify?.("Loaded probe candidate copy into editor.", "info");
        return true;
    }

    function reportLoadError(error) {
        const msg = error?.message || "Could not load probe candidate copy.";
        setDialogAlert(msg);
        window.EDIDWIZ.workspace?.notify?.(msg, "error");
    }

    function loadCandidate(entry) {
        if (!hasValue(entry?.edid_hex) || loadingCandidate) return;
        if (isWorkspaceBusy()) {
            const msg = "Finish the current action before loading a probe candidate.";
            setDialogAlert(msg);
            window.EDIDWIZ.workspace?.notify?.(msg, "warning");
            syncLoadButtons();
            return;
        }
        const loader = window.EDIDWIZ.workspace?.loadProbeCandidate;
        if (typeof loader !== "function") {
            const msg = "Loading probe candidate copies is unavailable right now.";
            setDialogAlert(msg);
            window.EDIDWIZ.workspace?.notify?.(msg, "warning");
            return;
        }
        const copy = {...entry};
        setDialogAlert("");
        setInlineConfirmClear(false);
        loadingCandidate = true;
        syncLoadButtons();
        try {
            const result = loader(copy);
            if (result && typeof result.then === "function") {
                result.then(
                    outcome => {
                        loadingCandidate = false;
                        handleLoadResult(outcome);
                        syncLoadButtons();
                    },
                    error => {
                        loadingCandidate = false;
                        syncLoadButtons();
                        reportLoadError(error);
                    }
                );
            } else {
                loadingCandidate = false;
                handleLoadResult(result);
                syncLoadButtons();
            }
        } catch (error) {
            loadingCandidate = false;
            syncLoadButtons();
            reportLoadError(error);
        }
    }

    function exportEntry(item) {
        const entry = item.data;
        const badgeInfo = outcomeInfo(entry.state);
        // Explicit non-identifying allowlist: never export raw edid_hex or original_hex (which contain display serial numbers).
        return {
            seq: item.seq,
            trial_id: entry.trial_id ?? null,
            timestamp: entry.timestamp ?? null,
            connector: entry.connector ?? null,
            label: entry.label ?? null,
            diff_summary: entry.diff_summary ?? null,
            state: entry.state ?? null,
            outcome: badgeInfo.text,
            edid_sha256: entry.edid_sha256 ?? null,
            original_sha256: entry.original_sha256 ?? null,
            signal_summary: entry.signal_summary ?? null,
            link_summary: entry.link_summary ?? null,
            dsc: entry.dsc ?? null,
            mode_switch: entry.mode_switch ?? null,
        };
    }

    function downloadExportPayload(items) {
        if (!items.length) return;
        const payload = JSON.stringify({
            version: 1,
            exported_at: new Date().toISOString(),
            includes_raw_edid: false,
            count: items.length,
            entries: items.map(exportEntry),
        }, null, 2);
        const blob = new Blob([payload], {type: "application/json"});
        if (typeof URL?.createObjectURL !== "function") return;
        const url = URL.createObjectURL(blob);
        const link = node("a");
        link.href = url;
        link.download = "probe-log.json";
        document.body.append(link);
        try {
            link.click();
        } finally {
            link.remove();
            if (typeof URL?.revokeObjectURL === "function") {
                window.setTimeout(() => URL.revokeObjectURL(url), 1000);
            }
        }
    }

    function exportJson() {
        if (!records.length) return;
        setInlineConfirmClear(false);
        const snapshotItems = records.slice();
        const snapshotClearVersion = clearVersion;
        const pending = [];
        for (const item of snapshotItems) {
            ensureRecordHashes(item);
            if (item.pendingHashes) pending.push(item.pendingHashes);
        }
        if (!pending.length) {
            downloadExportPayload(snapshotItems);
            return;
        }
        Promise.all(pending).finally(() => {
            if (clearVersion !== snapshotClearVersion || !snapshotItems.length) return;
            downloadExportPayload(snapshotItems);
        });
    }

    async function requestClear() {
        if (!records.length || confirmingClear) return;
        setDialogAlert("");
        const dialogFn = window.EDIDWIZ.workspace?.dialog ||
            window.EDIDWIZ.workspace?.ui?.dialog ||
            window.EDIDWIZ.ui?.dialog;
        if (typeof dialogFn === "function") {
            confirmingClear = true;
            try {
                const countText = records.length === 1
                    ? "1 recorded display trial and its captured in-memory EDID copy"
                    : `${records.length} recorded display trials and their captured in-memory EDID copies`;
                const answer = await dialogFn({
                    title: "Clear probe log?",
                    message: `This removes ${countText} from this tab and cannot be undone. Exported JSON files and display settings stay unchanged.`,
                    actions: [
                        {label: "Cancel", value: null},
                        {label: "Clear log", id: "probe-log-clear-confirm-btn", value: "clear", danger: true},
                    ],
                });
                if (answer === "clear") {
                    clear();
                    if (dialogEl?.open) closeBtnEl?.focus?.({preventScroll: true});
                } else if (dialogEl?.open) {
                    clearBtnEl?.focus?.({preventScroll: true});
                }
            } catch (error) {
                const msg = error?.message || "Finish the open dialog before clearing the probe log.";
                setDialogAlert(msg);
                window.EDIDWIZ.workspace?.notify?.(msg, "warning");
            } finally {
                confirmingClear = false;
            }
            return;
        }
        if (!inlineConfirmClear) {
            setInlineConfirmClear(true);
            return;
        }
        clear();
        if (dialogEl?.open) closeBtnEl?.focus?.({preventScroll: true});
    }

    function renderRows() {
        if (!tbodyEl) return;
        if (exportBtnEl) exportBtnEl.disabled = records.length === 0;
        if (clearBtnEl) {
            clearBtnEl.disabled = records.length === 0;
            setInlineConfirmClear(inlineConfirmClear && records.length > 0);
        }

        if (!records.length) {
            const emptyRow = node("tr");
            const cell = node("td", "No display trials recorded in this session yet.", "mod-empty");
            cell.colSpan = 6;
            emptyRow.append(cell);
            tbodyEl.replaceChildren(emptyRow);
            return;
        }

        const fragment = document.createDocumentFragment();
        for (const item of records) {
            const entry = item.data;
            const row = node("tr", null, "probe-log-row");

            row.append(node("td", String(item.seq), "probe-log-num"));

            const editCell = node("td", null, "probe-log-edit");
            editCell.append(node("strong", entry.label || entry.diff_summary || "Display trial"));
            const metaBits = [];
            if (hasValue(entry.connector)) metaBits.push(String(entry.connector));
            if (hasValue(entry.diff_summary) && entry.diff_summary !== entry.label) {
                metaBits.push(String(entry.diff_summary));
            }
            if (entry.mode_switch === true) metaBits.push("Mode switch");
            const timeText = formatTimestamp(entry.timestamp);
            if (timeText) metaBits.push(timeText);
            if (metaBits.length) {
                editCell.append(node("div", metaBits.join(" \u00b7 "), "guided-hint probe-log-meta"));
            }
            row.append(editCell);

            const outcomeCell = node("td", null, "probe-log-outcome");
            const badgeInfo = outcomeInfo(entry.state);
            outcomeCell.append(node("span", badgeInfo.text, badgeInfo.cls));
            row.append(outcomeCell);

            row.append(node("td", entry.signal_summary || "Not reported", "probe-log-signal"));
            row.append(node("td", formatLinkAndDsc(entry), "probe-log-link"));

            const actionsCell = node("td", null, "probe-log-actions");
            const hasEdid = typeof entry.edid_hex === "string" && entry.edid_hex.length > 0;
            const loadBtn = button(
                "Load copy",
                () => loadCandidate(entry),
                "mod-btn mod-btn-secondary mod-btn-small probe-log-load-btn"
            );
            loadBtn.dataset.hasEdid = hasEdid ? "true" : "false";
            actionsCell.append(loadBtn);
            row.append(actionsCell);

            fragment.append(row);
        }
        tbodyEl.replaceChildren(fragment);
        syncLoadButtons();
    }

    function ensureDialog() {
        const existing = document.getElementById(DIALOG_ID);
        if (existing && dialogEl === existing && tbodyEl) return dialogEl;
        if (existing && !tbodyEl) existing.remove();

        const dialog = node("dialog", null, "modal-dialog workspace-dialog probe-log-dialog");
        dialog.id = DIALOG_ID;
        dialog.setAttribute("aria-labelledby", TITLE_ID);

        const header = node("div", null, "modal-header");
        const title = node("h2", "Probe log", "modal-title");
        title.id = TITLE_ID;
        const closeIcon = button("\u00d7", closeDialog, "modal-close");
        closeIcon.setAttribute("aria-label", "Close probe log");
        closeIcon.autofocus = true;
        header.append(title, closeIcon);

        const body = node("div", null, "modal-body probe-log-body");
        body.append(node(
            "p",
            "Up to 50 recent display trials from this tab, newest first. Closing or reloading clears this scorecard. " +
            "Export JSON saves trial metadata and SHA-256 hashes only (no raw EDID bytes or display serial numbers).",
            "guided-hint"
        ));

        const alert = node("p", "", "workspace-warning probe-log-alert");
        alert.setAttribute("role", "alert");
        alert.hidden = true;
        body.append(alert);

        const tableWrap = node("div", null, "probe-log-table-wrap");
        const table = node("table", null, "diff-table probe-log-table");
        const thead = table.createTHead();
        const headRow = thead.insertRow();
        for (const label of ["#", "Edit", "Outcome", "Negotiated signal", "Link / DSC", "Actions"]) {
            const th = node("th", label);
            th.scope = "col";
            headRow.append(th);
        }
        const tbody = table.createTBody();
        tableWrap.append(table);
        body.append(tableWrap);

        const footer = node("div", null, "modal-footer");
        const exportBtn = button("Export JSON", exportJson, "mod-btn mod-btn-secondary");
        exportBtn.id = "probe-log-export-btn";
        exportBtn.title = "Export scorecard metadata and SHA-256 hashes as JSON (excludes raw EDID bytes and serial numbers).";
        const clearBtn = button("Clear log", requestClear, "mod-btn mod-btn-secondary");
        clearBtn.id = "probe-log-clear-btn";
        const closeBtn = button("Close", closeDialog, "mod-btn mod-btn-primary");
        footer.append(exportBtn, clearBtn, closeBtn);

        dialog.append(header, body, footer);
        dialog.addEventListener("close", onDialogClosed);
        dialog.addEventListener("click", event => {
            if (event.target !== dialog || !dialog.open || confirmingClear) return;
            const box = dialog.getBoundingClientRect();
            if (event.clientX < box.left || event.clientX > box.right ||
                event.clientY < box.top || event.clientY > box.bottom) {
                closeDialog();
            }
        });

        document.body.append(dialog);
        dialogEl = dialog;
        tbodyEl = tbody;
        alertEl = alert;
        exportBtnEl = exportBtn;
        clearBtnEl = clearBtn;
        closeBtnEl = closeIcon;
        renderRows();
        return dialog;
    }

    function record(entry) {
        if (!entry || typeof entry !== "object") return null;
        const trialId = hasValue(entry.trial_id) ? String(entry.trial_id) : "";
        const existingIndex = trialId
            ? records.findIndex(item => item.data.trial_id === trialId)
            : -1;

        let item;
        if (existingIndex >= 0) {
            item = records[existingIndex];
            const merged = normalizeEntry(entry, item.data);
            if (trialId) merged.trial_id = trialId;
            item.data = merged;
        } else {
            const normalized = normalizeEntry(entry);
            if (trialId) normalized.trial_id = trialId;
            item = {
                seq: nextSeq++,
                data: normalized,
                edidHexHashed: null,
                origHexHashed: null,
                pendingHashes: null,
            };
            records.unshift(item);
            if (records.length > MAX_ENTRIES) {
                records.length = MAX_ENTRIES;
            }
        }

        ensureRecordHashes(item);
        syncBadges();
        renderRows();
        return {...item.data};
    }

    function list() {
        return records.map(item => ({...item.data}));
    }

    function count() {
        return records.length;
    }

    function clear() {
        clearVersion += 1;
        records.length = 0;
        setInlineConfirmClear(false);
        setDialogAlert("");
        try {
            window.EDIDWIZ.clearTrialArtifacts?.();
        } catch (_) { /* Best-effort memory cleanup. */ }
        if (typeof document.dispatchEvent === "function" && typeof CustomEvent === "function") {
            try {
                document.dispatchEvent(new CustomEvent("edid-probe-log-cleared"));
            } catch (_) { /* Ignore event dispatch errors in minimal environments. */ }
        }
        syncBadges();
        renderRows();
    }

    function open() {
        const dialog = ensureDialog();
        if (!dialog.open) {
            const active = document.activeElement;
            returnTo = (active && typeof active.focus === "function") ? active : null;
        }
        setInlineConfirmClear(false);
        setDialogAlert("");
        renderRows();
        if (!dialog.open) {
            if (typeof dialog.showModal === "function") {
                dialog.showModal();
            } else {
                dialog.setAttribute("open", "");
            }
        }
        closeBtnEl?.focus?.({preventScroll: true});
    }

    if (typeof document.addEventListener === "function") {
        if (document.readyState === "loading") {
            document.addEventListener("DOMContentLoaded", syncBadges, {once: true});
        } else {
            syncBadges();
        }
        const onWorkspaceOrTrialChange = () => {
            if (dialogEl?.open) syncLoadButtons();
        };
        document.addEventListener("edid-trial-change", onWorkspaceOrTrialChange);
        document.addEventListener("edid-workspace-change", onWorkspaceOrTrialChange);
    }

    api.probeLog = Object.freeze({record, list, clear, open, count});
})();
