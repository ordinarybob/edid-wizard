/* Live negotiated display signal strip, trial diff rendering and server stop control. */
(() => {
    "use strict";
    const api = window.EDIDWIZ = window.EDIDWIZ || {};
    const byId = id => document.getElementById(id);

    const lastReadings = new Map();
    let activeConnector = null;
    let requestSeq = 0;
    let inFlight = null;
    let stopping = false;
    let stopped = false;
    let trialBusy = false;
    let initialized = false;

    function node(tag, text, className) {
        const el = document.createElement(tag);
        if (text != null) el.textContent = String(text);
        if (className) el.className = className;
        return el;
    }

    function formatNumber(value, decimals = 2) {
        const num = Number(value);
        if (!Number.isFinite(num)) return null;
        if (Math.abs(num - Math.round(num)) < 0.005) return String(Math.round(num));
        return String(Number(num.toFixed(decimals)));
    }

    function formatMode(reading) {
        const parts = [];
        if (reading.width != null && reading.height != null) {
            const base = reading.width + "\u00d7" + reading.height;
            const hz = reading.refresh_hz != null ? formatNumber(reading.refresh_hz, 2) : null;
            parts.push(hz ? base + " @ " + hz + " Hz" : base);
        } else if (reading.refresh_hz != null) {
            const hz = formatNumber(reading.refresh_hz, 2);
            if (hz) parts.push(hz + " Hz");
        }
        if (reading.connected === false) parts.push("Disconnected");
        if (reading.enabled === false) parts.push("Disabled");
        if (reading.dpms && (!parts.length || String(reading.dpms).toLowerCase() !== "on")) {
            parts.push("DPMS " + reading.dpms);
        }
        return parts.length ? parts.join(" \u00b7 ") : "Not reported";
    }

    function formatBitDepthAndFormat(reading) {
        const parts = [];
        if (reading.bpc != null) parts.push(reading.bpc + "-bit");
        if (reading.pixel_format) parts.push(String(reading.pixel_format));
        return parts.length ? parts.join(" ") : "Not reported";
    }

    function formatLink(reading) {
        const parts = [];
        if (reading.link_status) parts.push(String(reading.link_status));
        if (reading.link_rate) parts.push(String(reading.link_rate));
        return parts.length ? parts.join(" \u00b7 ") : "Not reported";
    }

    function formatHdr(reading) {
        if (reading.hdr_active === true) {
            return reading.hdr_format ? "Active (" + reading.hdr_format + ")" : "Active";
        }
        if (reading.hdr_active === false) {
            return reading.hdr_format ? "Off (" + reading.hdr_format + ")" : "Off";
        }
        if (reading.hdr_format) return String(reading.hdr_format);
        return "Not reported";
    }

    function formatVrr(reading) {
        if (reading.vrr_active === true) return "Active";
        if (reading.vrr_active === false) {
            if (reading.vrr_capable === true) return "Off (capable)";
            if (reading.vrr_capable === false) return "Off (not capable)";
            return "Off";
        }
        if (reading.vrr_capable === true) return "Capable (state not reported)";
        if (reading.vrr_capable === false) return "Not capable";
        return "Not reported";
    }

    function formatDsc(reading) {
        if (reading.dsc_active === true) return "Active";
        if (reading.dsc_active === false) return "Off";
        return "Not reported";
    }

    function formatScale(reading) {
        if (reading.scale == null) return "Not reported";
        const scaled = formatNumber(reading.scale, 2);
        return scaled ? scaled + "\u00d7" : "Not reported";
    }

    function formatDriverAndSources(reading) {
        const parts = [];
        if (reading.driver) parts.push(String(reading.driver));
        if (reading.compositor) parts.push(String(reading.compositor));
        const sources = Array.isArray(reading.sources)
            ? reading.sources.filter(item => item != null && String(item).trim() !== "").map(String)
            : [];
        if (sources.length) parts.push(sources.join(", "));
        if (reading.debugfs_enriched === true && !sources.some(s => s.toLowerCase().includes("debugfs"))) {
            parts.push("debugfs");
        }
        return parts.length ? parts.join(" \u00b7 ") : "Not reported";
    }

    function formatChangeValue(value) {
        if (value == null || value === "") return "Not reported";
        if (typeof value === "boolean") return value ? "Yes" : "No";
        return String(value);
    }

    function buildDetails(reading) {
        const entries = [
            ["Mode", formatMode(reading)],
            ["Bit depth & format", formatBitDepthAndFormat(reading)],
            ["Link", formatLink(reading)],
            ["HDR", formatHdr(reading)],
            ["VRR", formatVrr(reading)],
            ["DSC", formatDsc(reading)],
            ["Scale", formatScale(reading)],
            ["Driver & sources", formatDriverAndSources(reading)],
        ];
        const list = node("dl", null, "signal-details-grid");
        for (const [label, value] of entries) {
            const item = node("div", null, "signal-detail-item");
            const dt = node("dt", label, "signal-detail-label");
            const dd = node("dd", value, "signal-detail-value" + (value === "Not reported" ? " is-unreported" : ""));
            item.append(dt, dd);
            list.append(item);
        }
        return list;
    }

    function setDetailsExpanded(expanded) {
        const panel = byId("signal-details-panel");
        const toggle = byId("signal-details-toggle");
        if (panel) panel.hidden = !expanded;
        if (toggle) toggle.setAttribute("aria-expanded", String(Boolean(expanded)));
    }

    function hideStrip() {
        const strip = byId("signal-strip");
        const panel = byId("signal-details-panel");
        const summary = byId("signal-summary-text");
        if (strip) strip.hidden = true;
        setDetailsExpanded(false);
        if (panel) panel.replaceChildren();
        if (summary) summary.textContent = "Checking active signal\u2026";
    }

    function boundConnector() {
        const ws = api.workspace;
        if (!ws || typeof ws.snapshot !== "function" || typeof ws.readyForDevice !== "function") {
            return null;
        }
        const snap = ws.snapshot();
        return snap && ws.readyForDevice() ? snap.origin?.connector || null : null;
    }

    async function fetchJson(path, options = {}) {
        if (api.workspace && typeof api.workspace.request === "function") {
            return api.workspace.request(path, options);
        }
        const method = (options.method || "GET").toUpperCase();
        const headers = new Headers(options.headers);
        if (method === "POST") {
            const csrf = document.querySelector('meta[name="csrf-token"]')?.content;
            if (csrf) headers.set("X-CSRF-Token", csrf);
            if (options.body != null && !(options.body instanceof FormData)) {
                headers.set("Content-Type", "application/json");
            }
        }
        const response = await fetch(path, {
            ...options,
            method,
            headers,
            credentials: "same-origin",
            mode: "same-origin",
            cache: "no-store",
            referrerPolicy: "same-origin",
        });
        let data = null;
        const type = response.headers.get("Content-Type") || "";
        if (type.includes("application/json")) {
            try { data = await response.json(); } catch (_) { data = null; }
        }
        if (!response.ok || !data || typeof data !== "object") {
            const err = new Error(typeof data?.error === "string" ? data.error : "Request failed.");
            err.status = response.status;
            err.data = data;
            throw err;
        }
        return data;
    }

    function renderReading(reading) {
        const strip = byId("signal-strip");
        const summary = byId("signal-summary-text");
        const panel = byId("signal-details-panel");
        if (summary) summary.textContent = reading.summary || "Not reported";
        if (panel) panel.replaceChildren(buildDetails(reading));
        if (strip) strip.hidden = false;
    }

    function renderUnavailable(message) {
        const strip = byId("signal-strip");
        const summary = byId("signal-summary-text");
        const panel = byId("signal-details-panel");
        if (summary) summary.textContent = "Active signal unavailable";
        if (panel) panel.replaceChildren(node("p", message || "Active display signal could not be read.", "signal-unavailable"));
        if (strip) strip.hidden = false;
    }

    function refresh(connector, options = {}) {
        if (!connector || typeof connector !== "string") {
            activeConnector = null;
            requestSeq++;
            inFlight = null;
            hideStrip();
            return Promise.resolve(null);
        }
        if (inFlight && inFlight.connector === connector) {
            return inFlight.promise;
        }
        activeConnector = connector;
        const seq = ++requestSeq;
        const refreshBtn = byId("signal-refresh-btn");
        const strip = byId("signal-strip");
        const wasVisible = Boolean(strip && !strip.hidden);
        const explicit = Boolean(options?.explicit);
        if (refreshBtn && !stopped) refreshBtn.disabled = true;

        const promise = (async () => {
            try {
                const reading = await fetchJson("/api/signal/" + encodeURIComponent(connector));
                if (seq !== requestSeq) return null;
                if (!reading || typeof reading !== "object") {
                    renderUnavailable("The server returned an unexpected signal reading.");
                    return null;
                }
                lastReadings.set(connector, reading);
                renderReading(reading);
                return reading;
            } catch (error) {
                if (seq !== requestSeq) return null;
                if (error?.status === 404 && !wasVisible && !explicit) {
                    hideStrip();
                } else {
                    renderUnavailable(error?.message);
                }
                return null;
            } finally {
                if (inFlight && inFlight.seq === seq) inFlight = null;
                if (refreshBtn && !stopped) refreshBtn.disabled = false;
            }
        })();

        inFlight = {connector, seq, promise};
        return promise;
    }

    function getLast(connector) {
        if (!connector || typeof connector !== "string") return null;
        return lastReadings.get(connector) ?? null;
    }

    function renderTrialDiff(container, before, after, diff) {
        if (!container || typeof container.replaceChildren !== "function") return null;
        container.replaceChildren();

        const card = node("section", null, "signal-diff-card");
        card.setAttribute("aria-label", "Active display signal");
        card.append(node("div", "Active display signal", "signal-diff-header"));

        const downgrades = Array.isArray(diff?.downgrades) ? diff.downgrades.filter(Boolean) : [];
        if (downgrades.length) {
            const badge = node("div", null, "signal-downgrade-badge");
            badge.setAttribute("role", "alert");
            badge.append(node("strong", "Signal downgrade detected", "signal-downgrade-title"));
            const list = node("ul", null, "signal-downgrade-list");
            for (const warning of downgrades) {
                list.append(node("li", String(warning)));
            }
            badge.append(list);
            card.append(badge);
        }

        const summary = node("dl", null, "signal-diff-summary");
        for (const [label, text] of [
            ["Before", before?.summary || "Not captured"],
            ["Active now", after?.summary || "Not reported"],
        ]) {
            const row = node("div", null, "signal-diff-row");
            row.append(
                node("dt", label, "signal-diff-label"),
                node("dd", text, "signal-diff-value")
            );
            summary.append(row);
        }
        card.append(summary);

        const changes = Array.isArray(diff?.changes) ? diff.changes.filter(Boolean) : [];
        if (changes.length) {
            const list = node("ul", null, "signal-diff-changes");
            for (const change of changes) {
                const severity = ["info", "warning", "danger"].includes(change.severity)
                    ? change.severity
                    : "info";
                const item = node("li", null, "signal-change-item signal-change-" + severity);
                const labelText = change.label ? String(change.label) : (change.field ? String(change.field) : "");
                const messageText = change.message ? String(change.message) : "";
                if (messageText) {
                    if (labelText && !messageText.toLowerCase().startsWith(labelText.toLowerCase())) {
                        item.append(
                            node("strong", labelText + ": ", "signal-change-label"),
                            node("span", messageText, "signal-change-message")
                        );
                    } else {
                        item.append(node("span", messageText, "signal-change-message"));
                    }
                } else {
                    const delta = formatChangeValue(change.before) + " \u2192 " + formatChangeValue(change.after);
                    if (labelText) item.append(node("strong", labelText + ": ", "signal-change-label"));
                    item.append(node("span", delta, "signal-change-message"));
                }
                list.append(item);
            }
            card.append(list);
        }

        container.append(card);
        return card;
    }

    function fallbackDialog({title, message, content, actions, error = false}) {
        const dialog = node("dialog", null, "modal-dialog workspace-dialog signal-fallback-dialog");
        dialog.setAttribute("role", error ? "alertdialog" : "dialog");
        const headingId = "signal-fallback-title-" + Date.now();
        dialog.setAttribute("aria-labelledby", headingId);

        const header = node("div", null, "modal-header");
        const heading = node("h2", title || "Notice", "modal-title");
        heading.id = headingId;
        const closeBtn = node("button", "\u00d7", "modal-close");
        closeBtn.type = "button";
        closeBtn.setAttribute("aria-label", "Close");
        header.append(heading, closeBtn);

        const body = node("div", null, "modal-body");
        if (message) body.append(node("p", message, "workspace-message"));
        if (content) body.append(content);

        const footer = node("div", null, "modal-footer");
        dialog.append(header, body, footer);
        document.body.append(dialog);

        return new Promise(resolve => {
            let choice = null;
            const cleanup = () => {
                dialog.remove();
                resolve(choice);
            };
            closeBtn.addEventListener("click", () => dialog.close());
            const items = actions?.length ? actions : [{label: "Close", value: null}];
            for (const action of items) {
                const cls = "mod-btn " + (action.danger ? "mod-btn-write" : action.value ? "mod-btn-primary" : "mod-btn-secondary");
                const btn = node("button", action.label, cls);
                btn.type = "button";
                if (action.id) btn.id = action.id;
                if (action.disabled) btn.disabled = true;
                btn.addEventListener("click", () => {
                    choice = action.value;
                    dialog.close();
                });
                footer.append(btn);
            }
            dialog.addEventListener("click", event => {
                if (event.target !== dialog) return;
                const box = dialog.getBoundingClientRect();
                if (event.clientX < box.left || event.clientX > box.right ||
                    event.clientY < box.top || event.clientY > box.bottom) {
                    dialog.close();
                }
            });
            dialog.addEventListener("close", cleanup, {once: true});
            try {
                dialog.showModal();
                closeBtn.focus({preventScroll: true});
            } catch (_) {
                cleanup();
            }
        });
    }

    function openDialog(options) {
        const dialogFn = api.workspace?.ui?.dialog || api.workspace?.dialog;
        if (typeof dialogFn === "function") {
            return dialogFn(options);
        }
        return fallbackDialog(options);
    }

    function enterStoppedState() {
        stopped = true;
        document.body.classList.add("server-stopped");

        for (const dialog of document.querySelectorAll("dialog[open]")) {
            try { dialog.close(); } catch (_) { /* Ignore already-closing dialogs. */ }
        }

        let banner = byId("server-stopped-banner");
        if (!banner) {
            banner = node("div", "EDID Wizard server stopped. You may close this tab.", "server-stopped-banner");
            banner.id = "server-stopped-banner";
            banner.setAttribute("role", "alert");
            const header = byId("header");
            if (header && header.parentNode) {
                header.insertAdjacentElement("afterend", banner);
            } else {
                document.body.prepend(banner);
            }
        }

        for (const control of document.querySelectorAll("button, input, select, textarea")) {
            control.disabled = true;
        }
        for (const region of [byId("header"), byId("main"), byId("status-bar")]) {
            if (region) region.inert = true;
        }

        const statusText = byId("status-text");
        if (statusText) statusText.textContent = "EDID Wizard server stopped. You may close this tab.";
    }

    async function handleStopServer() {
        if (stopping || stopped) return;
        let choice = null;
        try {
            choice = await openDialog({
                title: "Stop EDID Wizard server?",
                message: "This stops the local EDID Wizard web server. Unsaved browser edits will not be preserved, and you will need to start EDID Wizard again to continue.",
                actions: [
                    {label: "Cancel", value: null},
                    {label: "Stop server", id: "confirm-stop-server-btn", value: "stop", danger: true},
                ],
            });
        } catch (error) {
            api.workspace?.notify?.(error?.message || "Finish the open dialog before stopping the server.", "warning");
            return;
        }
        if (choice !== "stop") return;

        const stopBtn = byId("stop-server-btn");
        stopping = true;
        if (stopBtn) stopBtn.disabled = true;

        try {
            const result = await fetchJson("/api/shutdown", {method: "POST", body: "{}"});
            if (result && result.shutting_down === false) {
                throw new Error(result.error || "The server refused to stop.");
            }
            enterStoppedState();
        } catch (error) {
            stopping = false;
            if (stopBtn && !stopped) stopBtn.disabled = false;
            const message = error?.data?.error || error?.message || "Could not stop the local EDID Wizard server.";
            const title = error?.status === 409
                ? "Cannot stop server while a display trial is active"
                : "Could not stop server";
            try {
                await openDialog({title, message, error: true});
            } catch (_) {
                api.workspace?.notify?.(message, "error");
            }
        }
    }

    function onWorkspaceChange() {
        if (stopped) return;
        const connector = boundConnector();
        if (!connector) {
            if (trialBusy && activeConnector && api.workspace?.snapshot?.()?.origin?.connector === activeConnector) {
                return;
            }
            activeConnector = null;
            requestSeq++;
            inFlight = null;
            hideStrip();
            return;
        }
        if (connector !== activeConnector) {
            refresh(connector);
        }
    }

    function onTrialChange(event) {
        trialBusy = Boolean(event?.detail?.busy);
        if (stopped || trialBusy) return;
        const connector = boundConnector();
        if (connector && connector !== activeConnector) {
            refresh(connector);
        }
    }

    function init() {
        if (initialized) return;
        initialized = true;

        const toggle = byId("signal-details-toggle");
        const panel = byId("signal-details-panel");
        if (toggle && panel) {
            toggle.addEventListener("click", () => {
                if (stopped) return;
                setDetailsExpanded(panel.hidden);
            });
        }

        const refreshBtn = byId("signal-refresh-btn");
        if (refreshBtn) {
            refreshBtn.addEventListener("click", () => {
                if (stopped) return;
                const connector = activeConnector || boundConnector();
                if (connector) refresh(connector, {explicit: true});
                else hideStrip();
            });
        }

        const stopBtn = byId("stop-server-btn");
        if (stopBtn) {
            stopBtn.addEventListener("click", () => {
                handleStopServer();
            });
        }

        document.addEventListener("edid-workspace-change", onWorkspaceChange);
        document.addEventListener("edid-trial-change", onTrialChange);
    }

    api.signal = Object.freeze({
        refresh,
        getLast,
        renderTrialDiff,
    });

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init, {once: true});
    } else {
        init();
    }
})();
