/* Live negotiated display signal strip, trial diff rendering and server stop control. */
(() => {
    "use strict";
    const api = window.EDIDWIZ = window.EDIDWIZ || {};
    const byId = id => document.getElementById(id);

    const lastReadings = new Map();
    const trialReadings = new Map();
    const activeTrialConnectors = new Set();
    let activeConnector = null;
    let activeOriginToken = null;
    let renderedStripKey = "";
    let requestSeq = 0;
    let inFlight = null;
    let hardwareInFlight = false;
    let stopping = false;
    let stopped = false;
    let trialBusy = false;
    let trialActive = false;
    let appliedDuringTrial = false;
    let lastTrialConnector = null;
    let initialized = false;
    let autoShutdownEnabled = false;
    let heartbeatTimer = null;
    let heartbeatIntervalMs = 15000;
    let leaveSent = false;
    let lifecycleBound = false;
    const clientId = createClientId();
    const polkitCancelledMessage = "Authentication was cancelled. No changes were made.";

    function createClientId() {
        if (typeof crypto?.randomUUID === "function") {
            return crypto.randomUUID();
        }
        const bytes = new Uint8Array(16);
        if (typeof crypto?.getRandomValues === "function") {
            crypto.getRandomValues(bytes);
        } else {
            for (let i = 0; i < bytes.length; i++) {
                bytes[i] = Math.floor(Math.random() * 256);
            }
        }
        return Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
    }

    function sendHeartbeat() {
        if (stopped || stopping || !autoShutdownEnabled) return;
        fetchJson("/api/session/heartbeat", {
            method: "POST",
            body: JSON.stringify({client_id: clientId}),
        }).catch(() => {});
    }

    function sendLeave() {
        if (leaveSent || stopped || stopping || !autoShutdownEnabled) return;
        leaveSent = true;
        if (heartbeatTimer !== null) {
            window.clearInterval(heartbeatTimer);
            heartbeatTimer = null;
        }
        const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
        if (!csrf) return;
        try {
            if (typeof navigator?.sendBeacon === "function" && typeof FormData === "function") {
                const fd = new FormData();
                fd.append("csrf_token", csrf);
                fd.append("client_id", clientId);
                if (navigator.sendBeacon("/api/session/leave", fd)) return;
            }
        } catch (_) {
            // Fall through to keepalive fetch fallback.
        }
        try {
            fetch("/api/session/leave", {
                method: "POST",
                keepalive: true,
                credentials: "same-origin",
                mode: "same-origin",
                referrerPolicy: "same-origin",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": csrf,
                },
                body: JSON.stringify({client_id: clientId}),
            }).catch(() => {});
        } catch (_) {
            // Ignore unload network errors.
        }
    }

    function onVisibilityChange() {
        if (document.visibilityState === "visible" && !stopped && !stopping && autoShutdownEnabled) {
            sendHeartbeat();
        }
    }

    function onPageShow(event) {
        if (!event?.persisted || stopped || stopping || !autoShutdownEnabled) return;
        leaveSent = false;
        sendHeartbeat();
        if (heartbeatTimer === null) {
            heartbeatTimer = window.setInterval(sendHeartbeat, heartbeatIntervalMs);
        }
    }

    function startSessionKeepalive(intervalMs) {
        if (stopped || stopping || autoShutdownEnabled) return;
        autoShutdownEnabled = true;
        leaveSent = false;
        heartbeatIntervalMs = Math.max(100, Math.min(60000, Number(intervalMs) || 15000));
        sendHeartbeat();
        heartbeatTimer = window.setInterval(sendHeartbeat, heartbeatIntervalMs);
        if (!lifecycleBound) {
            window.addEventListener("pagehide", sendLeave);
            window.addEventListener("pageshow", onPageShow);
            document.addEventListener("visibilitychange", onVisibilityChange);
            lifecycleBound = true;
        }
    }

    function stopSessionKeepalive() {
        if (heartbeatTimer !== null) {
            window.clearInterval(heartbeatTimer);
            heartbeatTimer = null;
        }
        autoShutdownEnabled = false;
        if (lifecycleBound) {
            window.removeEventListener("pagehide", sendLeave);
            window.removeEventListener("pageshow", onPageShow);
            document.removeEventListener("visibilitychange", onVisibilityChange);
            lifecycleBound = false;
        }
    }

    const detailTooltips = {
        "Mode": "Active resolution, refresh rate, and display power state (DPMS) reported for this output.",
        "Bit depth & format": "Negotiated wire color depth per channel (bits per component) and pixel encoding sent to the display.",
        "Link": "Physical connection status and negotiated link bandwidth between the GPU and display.",
        "HDR": "High Dynamic Range output state and active HDR signaling format.",
        "VRR": "Variable Refresh Rate (adaptive sync) support and current active state.",
        "DSC": "Display Stream Compression, used to carry high resolutions or refresh rates over the cable.",
        "Scale": "Desktop scaling factor applied by your compositor.",
        "Driver & sources": "Graphics driver, desktop compositor, and data sources used for this reading.",
        "Requested max depth": "Upper limit requested from the driver; not proof of the negotiated wire bit depth.",
        "DRM colorspace": "Colorimetry metadata sent over the link; separate from chroma subsampling or RGB/YCbCr format.",
        "Framebuffer format": "Pixel layout of the GPU scanout buffer; may differ from the cable signal format.",
        "Advertised preferred mode": "The display's EDID preferred timing, which may differ from the mode currently active.",
        "DisplayPort link": "Active DisplayPort lane count and per-lane link rate reported by DPCD or the driver.",
        "DP FEC capable": "Whether the DisplayPort sink reports Forward Error Correction (FEC) capability.",
        "DP DSC sink capable": "Whether the DisplayPort sink reports Display Stream Compression (DSC) capability.",
        "DisplayPort MST": "Whether Multi-Stream Transport (MST) is active on this DisplayPort connection.",
    };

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
        const mode = reading.vrr_mode ? String(reading.vrr_mode).trim() : "";
        const modeLower = mode.toLowerCase();
        if (reading.vrr_active === true) {
            return mode && !["active", "on", "true", "enabled"].includes(modeLower)
                ? "Active (" + mode + ")"
                : "Active";
        }
        if (mode) {
            if (modeLower === "auto" || modeLower === "automatic") {
                return "Auto (fullscreen)";
            }
            if (reading.vrr_active === false && reading.vrr_capable === true && modeLower === "off") {
                return "Off (capable)";
            }
            return mode;
        }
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
            ? reading.sources.filter(item => item != null && String(item).trim() !== "").map(s => String(s).trim())
            : [];
        const hasDebugfsSource = sources.some(s => s.toLowerCase().includes("debugfs"));
        const visibleSources = sources.filter(s => !s.toLowerCase().includes("debugfs"));
        if (visibleSources.length) parts.push(visibleSources.join(", "));
        if (reading.debugfs_enriched === true || (hasDebugfsSource && !reading.debugfs_access_limited)) {
            parts.push("hardware link details active");
        } else if (reading.debugfs_access_limited === true) {
            parts.push("hardware link details restricted");
        }
        return {
            text: parts.length ? parts.join(" \u00b7 ") : "Not reported",
            title: sources.length ? "Sources: " + sources.join(", ") : "",
        };
    }

    function formatChangeValue(value) {
        if (value == null || value === "") return "Not reported";
        if (typeof value === "boolean") return value ? "Yes" : "No";
        return String(value);
    }

    function buildDetails(reading) {
        const driverInfo = formatDriverAndSources(reading);
        const entries = [
            ["Mode", formatMode(reading), ""],
            ["Bit depth & format", formatBitDepthAndFormat(reading), ""],
            ["Link", formatLink(reading), ""],
            ["HDR", formatHdr(reading), ""],
            ["VRR", formatVrr(reading), ""],
            ["DSC", formatDsc(reading), ""],
            ["Scale", formatScale(reading), ""],
            ["Driver & sources", driverInfo.text, driverInfo.title],
        ];
        // Keep requested caps, colorimetry, buffer formats, and EDID preferred modes
        // distinctly labeled apart from negotiated wire bit depth / pixel format.
        if (reading.max_bpc != null) {
            entries.push(["Requested max depth", reading.max_bpc + "-bit cap (not confirmed wire depth)", ""]);
        }
        if (reading.colorspace) {
            entries.push(["DRM colorspace", String(reading.colorspace) + " (colorimetry, not chroma)", ""]);
        }
        if (reading.framebuffer_format) {
            entries.push(["Framebuffer format", String(reading.framebuffer_format) + " (buffer, not wire format)", ""]);
        }
        if (reading.preferred_mode) {
            entries.push(["Advertised preferred mode", String(reading.preferred_mode) + " (EDID preferred, not active)", ""]);
        }
        if (reading.dp_lanes != null || reading.dp_rate) {
            const dpParts = [];
            if (reading.dp_lanes != null) dpParts.push(reading.dp_lanes + " lanes");
            if (reading.dp_rate) dpParts.push(String(reading.dp_rate));
            entries.push(["DisplayPort link", dpParts.join(" \u00b7 "), ""]);
        }
        if (reading.dp_fec_capable != null) {
            const fecText = reading.dp_fec_capable === true
                ? "Yes"
                : reading.dp_fec_capable === false
                    ? "No"
                    : String(reading.dp_fec_capable);
            entries.push(["DP FEC capable", fecText, ""]);
        }
        if (reading.dp_dsc_capable != null) {
            const dscCapText = reading.dp_dsc_capable === true
                ? "Yes"
                : reading.dp_dsc_capable === false
                    ? "No"
                    : String(reading.dp_dsc_capable);
            entries.push(["DP DSC sink capable", dscCapText, ""]);
        }
        if (reading.dp_mst != null) {
            const mstText = reading.dp_mst === true
                ? "Active"
                : reading.dp_mst === false
                    ? "Off"
                    : String(reading.dp_mst);
            entries.push(["DisplayPort MST", mstText, ""]);
        }
        const list = node("dl", null, "signal-details-grid");
        for (const [label, value, valueTitle] of entries) {
            const item = node("div", null, "signal-detail-item");
            const dt = node("dt", label, "signal-detail-label");
            if (detailTooltips[label]) dt.title = detailTooltips[label];
            const dd = node("dd", value, "signal-detail-value" + (value === "Not reported" ? " is-unreported" : ""));
            if (valueTitle) dd.title = valueTitle;
            item.append(dt, dd);
            list.append(item);
        }
        return list;
    }

    function setHardwareButton(reading) {
        const hardwareBtn = byId("signal-hardware-btn");
        if (!hardwareBtn) return;
        const limited = Boolean(reading && reading.debugfs_access_limited === true);
        hardwareBtn.hidden = !limited;
        hardwareBtn.disabled = stopped || hardwareInFlight || !limited;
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
        renderedStripKey = "";
        if (strip) strip.hidden = true;
        setDetailsExpanded(false);
        setHardwareButton(null);
        if (panel) panel.replaceChildren();
        if (summary) summary.textContent = "Checking active signal\u2026";
    }

    function boundConnector() {
        const ws = api.workspace;
        if (!ws || typeof ws.snapshot !== "function") return null;
        const bound = typeof ws.isBound === "function"
            ? ws.isBound()
            : (typeof ws.readyForDevice === "function" ? ws.readyForDevice() : false);
        const snap = ws.snapshot();
        return snap && bound ? snap.origin?.connector || null : null;
    }

    function tabConnectorForTrial() {
        const bound = boundConnector();
        if (bound) return bound;
        const ws = api.workspace;
        if (!ws || typeof ws.snapshot !== "function") return activeConnector;
        const snap = ws.snapshot();
        if (snap) return snap.origin?.connector || null;
        if (typeof ws.readyReason === "function" && ws.readyReason() === "loading" && activeConnector) {
            return activeConnector;
        }
        return null;
    }

    function readingRenderKey(connector, reading, prefix) {
        try {
            return JSON.stringify(["reading", connector || "", prefix || "", reading || null]);
        } catch (_) {
            return "";
        }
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

    function shortUnavailableReason(message) {
        let clean = typeof message === "string" ? message.replace(/\s+/g, " ").trim() : "";
        clean = clean.replace(/^Active signal unavailable:\s*/i, "");
        if (!clean) return "could not be read.";
        const firstSentence = clean.split(/(?<=[.!?])\s+/)[0] || clean;
        return firstSentence.length > 96 ? firstSentence.slice(0, 95).trimEnd() + "\u2026" : firstSentence;
    }

    function renderReading(reading, connector = activeConnector) {
        const strip = byId("signal-strip");
        const summary = byId("signal-summary-text");
        const panel = byId("signal-details-panel");
        const baseSummary = reading.summary || "Not reported";
        const prefix = trialActive && !appliedDuringTrial ? "Pre-trial signal \u00b7 " : "";
        const nextKey = readingRenderKey(connector, reading, prefix);
        if (nextKey && nextKey === renderedStripKey && strip && !strip.hidden && panel && panel.childElementCount > 0) {
            setHardwareButton(reading);
            return false;
        }
        renderedStripKey = nextKey;
        if (summary) summary.textContent = prefix + baseSummary;
        if (panel) panel.replaceChildren(buildDetails(reading));
        setHardwareButton(reading);
        if (strip) strip.hidden = false;
        return true;
    }

    function renderUnavailable(message, connector = activeConnector) {
        if (connector && typeof connector === "string") {
            lastReadings.delete(connector);
        }
        renderedStripKey = "";
        const strip = byId("signal-strip");
        const summary = byId("signal-summary-text");
        const panel = byId("signal-details-panel");
        const full = typeof message === "string" && message.trim()
            ? message.trim()
            : "Active display signal could not be read.";
        if (summary) summary.textContent = "Active signal unavailable: " + shortUnavailableReason(full);
        if (panel) panel.replaceChildren(node("p", full, "signal-unavailable"));
        setHardwareButton(null);
        if (strip) strip.hidden = false;
    }

    function applyReading(connector, reading, options = {}) {
        if (stopped || !connector || typeof connector !== "string" || !reading || typeof reading !== "object") {
            return null;
        }
        const isTrial = Boolean(options?.trialActive);
        const tabConnector = tabConnectorForTrial();
        if (isTrial) {
            if (!tabConnector || tabConnector !== connector) {
                return null;
            }
            trialActive = true;
            appliedDuringTrial = true;
            trialReadings.set(connector, reading);
        } else {
            if (api.workspace && typeof api.workspace.snapshot === "function" && tabConnector !== connector) {
                return null;
            }
            if (options && "trialActive" in options) {
                appliedDuringTrial = false;
            }
            lastReadings.set(connector, reading);
        }
        activeConnector = connector;
        const prefix = trialActive && !appliedDuringTrial ? "Pre-trial signal \u00b7 " : "";
        const strip = byId("signal-strip");
        const panel = byId("signal-details-panel");
        const nextKey = readingRenderKey(connector, reading, prefix);
        const unchanged = Boolean(
            nextKey && nextKey === renderedStripKey && strip && !strip.hidden && panel && panel.childElementCount > 0
        );
        if (inFlight || !unchanged) {
            requestSeq++;
            inFlight = null;
        }
        const refreshBtn = byId("signal-refresh-btn");
        if (refreshBtn && !stopped) refreshBtn.disabled = false;
        if (unchanged) {
            setHardwareButton(reading);
        } else {
            renderReading(reading, connector);
        }
        return reading;
    }

    function pushTrialSignal(connector, reading) {
        return applyReading(connector, reading, {trialActive: true});
    }

    async function readHardwareDetails(connector) {
        const target = connector || activeConnector || boundConnector();
        if (!target || stopped || hardwareInFlight) return null;
        const seq = requestSeq;
        const hardwareBtn = byId("signal-hardware-btn");
        hardwareInFlight = true;
        if (hardwareBtn) hardwareBtn.disabled = true;
        try {
            const reading = await fetchJson("/api/signal/" + encodeURIComponent(target) + "/hardware", {
                method: "POST",
                body: "{}",
            });
            if (seq !== requestSeq || target !== activeConnector) return null;
            if (!reading || typeof reading !== "object") {
                api.workspace?.notify?.("The server returned an unexpected hardware signal reading.", "error");
                return null;
            }
            if (trialActive) {
                trialReadings.set(target, reading);
                appliedDuringTrial = true;
            } else {
                lastReadings.set(target, reading);
            }
            renderReading(reading, target);
            if (reading.debugfs_enriched === true) {
                api.workspace?.notify?.("Hardware link details updated for " + target + ".");
            }
            return reading;
        } catch (error) {
            if (seq !== requestSeq || target !== activeConnector) return null;
            if (error?.data?.code === "polkit_cancelled") {
                api.workspace?.notify?.(polkitCancelledMessage);
                return null;
            }
            const context = {action: "signal", connector: target, allowExport: false};
            if (error?.data?.needs_sudo) {
                if (typeof api.workspace?.reportError === "function") {
                    api.workspace.reportError(error, context);
                } else {
                    const cli = api.workspace?.adminCli?.() ||
                        document.querySelector('meta[name="admin-cli"]')?.content || "edid-wizard";
                    const message = (error?.message || "Administrator access is required.") +
                        "\nRun: sudo " + cli + " signal " + target;
                    openDialog({title: "Hardware link details unavailable", message, error: true}).catch(() => {
                        api.workspace?.notify?.(message, "error");
                    });
                }
                return null;
            }
            api.workspace?.notify?.(error?.message || "Could not read hardware link details.", "error");
            return null;
        } finally {
            hardwareInFlight = false;
            const current = (trialActive && appliedDuringTrial ? trialReadings.get(activeConnector) : null) ||
                lastReadings.get(activeConnector) || null;
            setHardwareButton(current);
        }
    }

    function refresh(connector, options = {}) {
        if (stopped) return Promise.resolve(null);
        const force = Boolean(options?.force);
        const clearCached = Boolean(options?.clearCached);
        if (!connector || typeof connector !== "string") {
            activeConnector = null;
            activeOriginToken = null;
            appliedDuringTrial = false;
            requestSeq++;
            inFlight = null;
            hideStrip();
            return Promise.resolve(null);
        }
        if (!force && inFlight && inFlight.connector === connector) {
            return inFlight.promise;
        }
        const refreshBtn = byId("signal-refresh-btn");
        const strip = byId("signal-strip");
        const summary = byId("signal-summary-text");
        const panel = byId("signal-details-panel");
        const switching = connector !== activeConnector || Boolean(strip && strip.hidden);
        activeConnector = connector;
        const snap = api.workspace?.snapshot?.() || null;
        if (snap?.origin?.connector === connector && snap.origin?.token) {
            activeOriginToken = snap.origin.token;
        }
        if (switching || clearCached) {
            lastReadings.delete(connector);
        }
        if (switching) {
            renderedStripKey = "";
            appliedDuringTrial = false;
            if (summary) summary.textContent = "Checking active signal for " + connector + "\u2026";
            if (panel) panel.replaceChildren();
            setDetailsExpanded(false);
            setHardwareButton(null);
            if (strip) strip.hidden = false;
        }
        const seq = ++requestSeq;
        if (refreshBtn && !stopped) refreshBtn.disabled = true;

        const promise = (async () => {
            try {
                const reading = await fetchJson("/api/signal/" + encodeURIComponent(connector));
                if (seq !== requestSeq || stopped) return null;
                if (!reading || typeof reading !== "object") {
                    renderUnavailable("The server returned an unexpected signal reading.", connector);
                    return null;
                }
                lastReadings.set(connector, reading);
                renderReading(reading, connector);
                return reading;
            } catch (error) {
                if (seq !== requestSeq || stopped) return null;
                renderUnavailable(error?.message, connector);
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

        const changes = Array.isArray(diff?.changes) ? diff.changes.filter(Boolean) : [];
        const hasAnySummary = Boolean(before?.summary || after?.summary);
        if (!hasAnySummary && !changes.length && !downgrades.length) {
            card.append(node("p", "Active signal comparison unavailable", "signal-unavailable"));
            container.append(card);
            return card;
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

        if (before && after) {
            const watched = [
                ["refresh_hz", "refresh rate"],
                ["bpc", "bit depth"],
                ["pixel_format", "pixel format"],
                ["hdr_active", "HDR"],
                ["vrr_active", "VRR"],
                ["link_rate", "link rate"],
                ["dsc_active", "DSC"],
            ];
            const dropped = watched
                .filter(([field]) => before[field] != null && after[field] == null)
                .map(([, label]) => label);
            if (dropped.length) {
                card.append(node("p", "Partial comparison: " + dropped.join(", ") + " not reported.", "signal-unavailable"));
            }
        }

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

    function cachedCapabilities() {
        const ws = api.workspace;
        if (!ws) return null;
        if (typeof ws.capabilities === "function") return ws.capabilities();
        if (typeof ws.getCapabilities === "function") return ws.getCapabilities();
        return null;
    }

    function applyCapabilities(caps) {
        if (caps && caps.auto_shutdown === true && !stopped && !stopping) {
            startSessionKeepalive(caps.heartbeat_interval_ms);
        }
        const stopBtn = byId("stop-server-btn");
        if (!stopBtn) return;
        const disabledTitle = "Stopping the server from the browser is disabled for this session.";
        if (caps && caps.can_shutdown === false) {
            stopBtn.hidden = true;
            stopBtn.disabled = true;
            stopBtn.setAttribute("aria-disabled", "true");
            stopBtn.title = disabledTitle;
        } else {
            stopBtn.hidden = false;
            stopBtn.disabled = stopped || stopping;
            if (stopBtn.disabled) stopBtn.setAttribute("aria-disabled", "true");
            else stopBtn.removeAttribute("aria-disabled");
            if (!stopBtn.title || stopBtn.title === disabledTitle) {
                stopBtn.title = "Stop the local EDID Wizard server";
            }
        }
    }

    function enterStoppedState() {
        if (stopped) return;
        stopped = true;
        stopSessionKeepalive();
        requestSeq++;
        inFlight = null;
        renderedStripKey = "";
        trialReadings.clear();
        activeTrialConnectors.clear();
        document.removeEventListener("edid-workspace-change", onWorkspaceChange);
        document.removeEventListener("edid-trial-change", onTrialChange);
        document.removeEventListener("edid-capabilities-change", onCapabilitiesChange);
        document.removeEventListener("keydown", onDocumentKeydown);
        document.removeEventListener("click", onDocumentClick);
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
        document.dispatchEvent(new CustomEvent("edid-server-stopped"));
    }

    async function handleStopServer() {
        if (stopping || stopped) return;
        if (cachedCapabilities()?.can_shutdown === false) return;
        const stopBtn = byId("stop-server-btn");
        const moreMenu = byId("header-more-menu");
        if (moreMenu && stopBtn && moreMenu.contains(stopBtn)) moreMenu.open = false;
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

        stopping = true;
        if (stopBtn) stopBtn.disabled = true;

        try {
            const result = await fetchJson("/api/shutdown", {method: "POST", body: "{}"});
            if (result?.shutting_down !== true) {
                throw new Error(result?.error || "The server did not confirm shutdown.");
            }
            enterStoppedState();
        } catch (error) {
            stopping = false;
            if (stopBtn && !stopped) stopBtn.disabled = false;
            const message = error?.data?.error || error?.message || "Could not stop the local EDID Wizard server.";
            const title = error?.status === 409
                ? "Cannot stop server while an operation is active"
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
        const snap = api.workspace?.snapshot?.() || null;
        const snapConnector = snap?.origin?.connector || null;
        const originToken = snap?.origin?.token || null;
        if (snapConnector !== lastTrialConnector) lastTrialConnector = null;
        const connector = boundConnector();
        if (!connector) {
            if (snapConnector && snapConnector === activeConnector &&
                (trialActive || lastTrialConnector === snapConnector ||
                    (trialBusy && activeTrialConnectors.has(snapConnector)))) {
                return;
            }
            activeConnector = null;
            activeOriginToken = null;
            appliedDuringTrial = false;
            requestSeq++;
            inFlight = null;
            hideStrip();
            return;
        }
        if (connector !== activeConnector) {
            activeOriginToken = originToken;
            refresh(connector, {clearCached: true});
        } else if (originToken && originToken !== activeOriginToken) {
            activeOriginToken = originToken;
            refresh(connector, {force: true, clearCached: true});
        }
    }

    function onTrialChange(event) {
        if (stopped) return;
        const detail = event?.detail || {};
        const prevActive = trialActive;
        const wasAppliedDuringTrial = appliedDuringTrial;
        trialBusy = Boolean(detail.busy);
        const hasExplicitActive = detail.active !== undefined || detail.unknown !== undefined;
        const anyTrialActive = hasExplicitActive ? Boolean(detail.active) : trialBusy;
        const snap = api.workspace?.snapshot?.() || null;
        const snapConnector = snap?.origin?.connector || null;
        const hasActiveList = Array.isArray(detail.active_connectors);
        const activeList = hasActiveList ? detail.active_connectors : [];
        const keptList = Array.isArray(detail.kept_connectors) ? detail.kept_connectors : [];
        activeTrialConnectors.clear();
        for (const name of activeList) {
            if (typeof name === "string" && name) activeTrialConnectors.add(name);
        }
        if (snapConnector && (activeList.includes(snapConnector) || keptList.includes(snapConnector))) {
            lastTrialConnector = snapConnector;
        } else if (snapConnector !== lastTrialConnector) {
            lastTrialConnector = null;
        }
        const target = boundConnector() || snapConnector;
        trialActive = Boolean(
            anyTrialActive && target && (!hasActiveList || activeList.includes(target))
        );
        if (!trialActive) {
            appliedDuringTrial = false;
            trialReadings.clear();
        }
        const pendingSignals = detail.pending_signals && typeof detail.pending_signals === "object"
            ? detail.pending_signals
            : null;
        if (trialActive && pendingSignals && target &&
            pendingSignals[target] && typeof pendingSignals[target] === "object") {
            if (snapConnector === target) lastTrialConnector = target;
            applyReading(target, pendingSignals[target], {trialActive: true});
            return;
        }
        if (prevActive !== trialActive && activeConnector) {
            const cached = lastReadings.get(activeConnector);
            if (cached) {
                renderReading(cached, activeConnector);
            } else if (!trialActive && wasAppliedDuringTrial) {
                renderedStripKey = "";
                if (!trialBusy) {
                    refresh(activeConnector);
                    return;
                }
            }
        }
        if (trialBusy) return;
        const connector = boundConnector();
        if (connector && connector !== activeConnector) {
            activeOriginToken = snap?.origin?.token || null;
            refresh(connector, {clearCached: true});
        }
    }

    function onCapabilitiesChange() {
        if (stopped) return;
        applyCapabilities(cachedCapabilities());
    }

    function onDocumentKeydown(event) {
        if (event.key !== "Escape" || document.querySelector("dialog[open]")) return;
        const panel = byId("signal-details-panel");
        if (panel && !panel.hidden) {
            setDetailsExpanded(false);
            byId("signal-details-toggle")?.focus?.({preventScroll: true});
        }
    }

    function onDocumentClick(event) {
        const panel = byId("signal-details-panel");
        if (!panel || panel.hidden) return;
        const target = event.target;
        if (!target || typeof target.closest !== "function") return;
        if (panel.contains(target)) return;
        const toggle = byId("signal-details-toggle");
        if (toggle && toggle.contains(target)) return;
        setDetailsExpanded(false);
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

        const hardwareBtn = byId("signal-hardware-btn");
        if (hardwareBtn) {
            hardwareBtn.addEventListener("click", () => {
                if (stopped) return;
                readHardwareDetails(activeConnector || boundConnector());
            });
        }

        const refreshBtn = byId("signal-refresh-btn");
        if (refreshBtn) {
            refreshBtn.addEventListener("click", () => {
                if (stopped) return;
                const connector = activeConnector || boundConnector();
                if (connector) refresh(connector, {force: true, clearCached: true});
                else hideStrip();
            });
        }

        const diagnoseBtn = byId("signal-diagnose-btn");
        if (diagnoseBtn) {
            diagnoseBtn.addEventListener("click", () => {
                if (stopped) return;
                window.EDIDWIZ?.diagnose?.open?.();
            });
        }

        const stopBtn = byId("stop-server-btn");
        if (stopBtn) {
            stopBtn.addEventListener("click", () => {
                handleStopServer();
            });
        }

        const ws = api.workspace;
        if (ws && (typeof ws.capabilities === "function" || typeof ws.getCapabilities === "function")) {
            const initialCaps = cachedCapabilities();
            if (initialCaps) applyCapabilities(initialCaps);
        } else {
            fetchJson("/api/capabilities").then(caps => {
                if (!stopped && caps && typeof caps === "object") applyCapabilities(caps);
            }).catch(() => {});
        }

        document.addEventListener("edid-workspace-change", onWorkspaceChange);
        document.addEventListener("edid-trial-change", onTrialChange);
        document.addEventListener("edid-capabilities-change", onCapabilitiesChange);
        document.addEventListener("keydown", onDocumentKeydown);
        document.addEventListener("click", onDocumentClick);

        const initialConnector = boundConnector();
        if (initialConnector && initialConnector !== activeConnector) {
            activeOriginToken = api.workspace?.snapshot?.()?.origin?.token || null;
            refresh(initialConnector, {clearCached: true});
        }
    }

    api.signal = Object.freeze({
        refresh,
        readHardwareDetails,
        getLast,
        renderTrialDiff,
        applyReading,
        pushTrialSignal,
        isStopped: () => stopped,
    });

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init, {once: true});
    } else {
        init();
    }
})();
