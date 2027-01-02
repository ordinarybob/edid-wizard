/* Plain-text rendering, native dialogs, field highlights and tab-local history. */
(() => {
    "use strict";
    const api = window.EDIDWIZ ||= {};
    const byId = id => document.getElementById(id);

    function node(tag, text, className) {
        const el = document.createElement(tag);
        if (text != null) el.textContent = text;
        if (className) el.className = className;
        return el;
    }

    function button(text, fn, className = "mod-btn") {
        const el = node("button", text, className);
        el.type = "button";
        el.addEventListener("click", fn);
        return el;
    }

    function readable(value) {
        if (value == null) return "—";
        if (typeof value === "boolean") return value ? "Yes" : "No";
        if (typeof value === "object") return JSON.stringify(value);
        return String(value);
    }

    const SECTION_LABELS = {
        base: "Base block",
        cta: "CTA",
        displayid: "DisplayID",
    };

    const TOKEN_LABELS = {
        dtd: "DTD",
        dtds: "DTDs",
        hdr: "HDR",
        sdr: "SDR",
        vrr: "VRR",
        dsc: "DSC",
        frl: "FRL",
        tmds: "TMDS",
        hdmi: "HDMI",
        hf: "HDMI Forum",
        vsdb: "VSDB",
        dpms: "DPMS",
        eotf: "EOTF",
        bt2020: "BT.2020",
        dci: "DCI",
        p3: "P3",
        rgb: "RGB",
        ycc: "YCbCr",
        ycbcr: "YCbCr",
        allm: "ALLM",
        qms: "QMS",
        fva: "FVA",
        fapa: "FAPA",
        scdc: "SCDC",
        vic: "VIC",
        vics: "VICs",
        lpcm: "LPCM",
        edid: "EDID",
        id: "ID",
        oui: "OUI",
        ce: "CE",
        it: "IT",
        pt: "PT",
        qs: "QS",
        qy: "QY",
    };

    const UNIT_SUFFIXES = [
        ["_cd_m2", " (cd/m²)"],
        ["_khz", " (kHz)"],
        ["_mhz", " (MHz)"],
        ["_hz", " (Hz)"],
        ["_kbps", " (kbit/s)"],
        ["_kib", " (KiB)"],
        ["_ms", " (ms)"],
        ["_mm", " (mm)"],
        ["_cm", " (cm)"],
        ["_us", " (µs)"],
    ];

    const AMBIGUOUS_TOOLTIP_LEAVES = new Set([
        "name", "model_year", "version", "revision", "index",
        "type", "width", "height", "rate",
        "product_code", "serial_number", "manufacturer",
    ]);

    const OPERATION_LABELS = {
        set_monitor_name: "Renamed monitor",
        set_monitor_serial: "Updated text serial",
        set_display_text: "Updated display text",
        set_base_features: "Updated base features",
        set_manufacturer: "Updated manufacturer ID",
        set_model_code: "Updated model code",
        set_serial_number: "Updated serial number",
        set_range_limits: "Updated range limits",
        set_display_range_limits: "Updated range limits",
        set_chromaticity: "Updated color primaries",
        set_gamma: "Updated gamma",
        set_screen_size: "Updated screen size",
        add_resolution: "Added resolution",
        remove_resolution: "Removed resolution",
        add_dtd: "Added detailed timing",
        edit_dtd: "Updated detailed timing",
        remove_dtd: "Removed detailed timing",
        add_video_mode: "Added video format",
        remove_video_mode: "Removed video format",
        add_audio_mode: "Added audio format",
        remove_audio_mode: "Removed audio format",
        set_hdr: "Updated HDR metadata",
        set_hdr_metadata: "Updated HDR metadata",
        set_hdr_static_metadata: "Updated HDR metadata",
        set_colorimetry: "Updated colorimetry",
        set_speakers: "Updated speakers",
        set_video_capability: "Updated video capability",
        set_hdmi_vsdb: "Updated HDMI settings",
        set_hf_vsdb: "Updated HDMI Forum settings",
        set_vrr_goal: "Updated VRR range",
        cap_refresh: "Capped refresh rate",
        limit_color_depth: "Limited color depth",
        force_rgb_444: "Forced RGB 4:4:4",
        unlock_color_depth: "Unlocked color depth",
        remove_hdr_vendor_block: "Removed HDR vendor block",
        strip_audio_for_bandwidth: "Stripped audio for bandwidth",
        restore_history: "Restored previous copy",
        resolve_defaults: "Resolved default blocks",
        copy_extensions: "Copied extensions",
        replace_extensions: "Replaced extensions",
    };

    function formatSegment(rawSegment, isFirst = false) {
        const indices = [];
        let base = rawSegment.replace(/\[(\d+)\]/g, (_, idx) => {
            indices.push(`#${Number(idx) + 1}`);
            return "";
        });
        let unit = "";
        for (const [suffix, display] of UNIT_SUFFIXES) {
            if (base.endsWith(suffix)) {
                base = base.slice(0, -suffix.length);
                unit = display;
                break;
            }
        }
        if (isFirst && Object.hasOwn(SECTION_LABELS, base)) {
            return SECTION_LABELS[base] + (indices.length ? " " + indices.join(" ") : "") + unit;
        }
        if (base === "dci_p3") {
            return "DCI-P3" + (indices.length ? " " + indices.join(" ") : "") + unit;
        }
        if (base === "hf_vsdb") {
            return "HDMI Forum VSDB" + (indices.length ? " " + indices.join(" ") : "") + unit;
        }
        const words = base.split("_").filter(Boolean).map((word, idx) => {
            const lower = word.toLowerCase();
            if (Object.hasOwn(TOKEN_LABELS, lower)) return TOKEN_LABELS[lower];
            if (idx === 0) return lower.charAt(0).toUpperCase() + lower.slice(1);
            return lower;
        });
        const text = words.join(" ") || base;
        return text + (indices.length ? " " + indices.join(" ") : "") + unit;
    }

    function formatFieldLabel(fieldPath) {
        if (fieldPath == null || fieldPath === "") return "";
        const parts = String(fieldPath).split(".").filter(Boolean);
        return parts.map((part, i) => formatSegment(part, i === 0)).join(" · ");
    }

    function formatDiffValue(value, depth = 0, seen = null) {
        if (value == null) return "—";
        if (typeof value === "boolean") return value ? "Yes" : "No";
        if (typeof value !== "object") return String(value);
        if (depth >= 3) return "…";
        const visited = seen || new WeakSet();
        if (visited.has(value)) return "…";
        visited.add(value);
        if (Array.isArray(value)) {
            if (!value.length) return "None";
            const hasObjects = value.some(item => item && typeof item === "object");
            if (!hasObjects) return value.map(item => formatDiffValue(item, depth + 1, visited)).join(", ");
            return value.map((item, idx) => {
                const formatted = formatDiffValue(item, depth + 1, visited);
                return item && typeof item === "object" ? `#${idx + 1}: ${formatted}` : formatted;
            }).join(" · ");
        }
        const entries = Object.entries(value).filter(([, v]) => v !== undefined);
        if (!entries.length) return "None";
        const text = entries.map(([k, v]) => `${formatSegment(k)}: ${formatDiffValue(v, depth + 1, visited)}`).join(" · ");
        return depth > 0 ? `(${text})` : text;
    }

    function resolveDiffTooltipKey(fieldPath) {
        if (typeof fieldPath !== "string" || !fieldPath) return null;
        const dict = window.TOOLTIPS;
        if (!dict) return null;
        if (Object.hasOwn(dict, fieldPath) && dict[fieldPath]?.description) return fieldPath;
        const normalized = fieldPath.replace(/\[\d+\]/g, "");
        if (normalized !== fieldPath && Object.hasOwn(dict, normalized) && dict[normalized]?.description) {
            return normalized;
        }
        const parts = normalized.split(".").filter(Boolean);
        const leaf = parts.at(-1);
        if (!leaf) return null;
        if (parts.length > 1 && ["base", "cta", "displayid"].includes(parts[0])) {
            const qualified = `${parts[0]}.${leaf}`;
            if (Object.hasOwn(dict, qualified) && dict[qualified]?.description) return qualified;
        }
        if (AMBIGUOUS_TOOLTIP_LEAVES.has(leaf)) return null;
        if (Object.hasOwn(dict, leaf) && dict[leaf]?.description) return leaf;
        return null;
    }

    function fallbackCopy(text) {
        const area = document.createElement("textarea");
        area.value = text;
        area.setAttribute("readonly", "");
        area.style.position = "fixed";
        area.style.opacity = "0";
        area.style.pointerEvents = "none";
        const active = document.activeElement;
        document.body.append(area);
        let ok = false;
        try {
            area.select();
            ok = Boolean(document.execCommand?.("copy"));
        } catch (_) {
            ok = false;
        } finally {
            area.remove();
            if (active && typeof active.focus === "function") {
                try { active.focus({preventScroll: true}); } catch (_) { /* ignore */ }
            }
        }
        return ok;
    }

    function copyButton(text, label = "Copy") {
        const content = String(text ?? "");
        const btn = node("button", label, "copy-btn");
        btn.type = "button";
        btn.setAttribute("aria-label", label);
        let revertTimer = null;
        const reset = () => {
            btn.textContent = label;
            btn.classList.remove("copied");
            btn.setAttribute("aria-label", label);
        };
        btn.addEventListener("click", async () => {
            clearTimeout(revertTimer);
            let ok = false;
            try {
                if (navigator.clipboard?.writeText) {
                    await navigator.clipboard.writeText(content);
                    ok = true;
                } else {
                    ok = fallbackCopy(content);
                }
            } catch (_) {
                ok = fallbackCopy(content);
            }
            if (ok) {
                btn.textContent = "Copied";
                btn.classList.add("copied");
                btn.setAttribute("aria-label", "Copied");
            } else {
                btn.textContent = "Copy failed";
                btn.setAttribute("aria-label", "Copy failed");
            }
            revertTimer = window.setTimeout(reset, 1600);
        });
        return btn;
    }

    function renderTechnicalDetails(entries, {open = false, summary = "Technical details & checksums"} = {}) {
        const rows = (Array.isArray(entries) ? entries : []).filter(entry =>
            Array.isArray(entry) && entry[1] != null && String(entry[1]) !== "");
        if (!rows.length) return document.createDocumentFragment();
        const details = node("details", null, "technical-details");
        details.open = Boolean(open);
        details.append(node("summary", summary));
        const list = node("dl", null, "technical-details-list");
        for (const [rowLabel, value, copyable = false, codeClass = "workspace-digest"] of rows) {
            const valText = String(value);
            const term = node("dt", String(rowLabel || ""));
            const def = node("dd");
            const code = node("code", valText, codeClass);
            def.append(code);
            if (copyable) def.append(" ", copyButton(valText, `Copy ${rowLabel || "value"}`));
            list.append(term, def);
        }
        details.append(list);
        return details;
    }

    function issueParts(item) {
        if (typeof item === "string") {
            const trimmed = item.trim();
            return {core: trimmed, display: trimmed};
        }
        if (item && typeof item === "object") {
            const msg = typeof item.message === "string" ? item.message.trim() : "";
            const rem = typeof item.remediation === "string" ? item.remediation.trim() : "";
            const core = msg || rem || readable(item);
            const display = msg && rem && !msg.includes(rem) ? `${msg} (${rem})` : core;
            return {core, display};
        }
        const text = String(item ?? "").trim();
        return {core: text, display: text};
    }

    function formatOperationLabel(opType) {
        if (typeof opType !== "string" || !opType) return "";
        if (Object.hasOwn(OPERATION_LABELS, opType)) return OPERATION_LABELS[opType];
        const stripped = opType.replace(/^(set|mod)_/, "");
        return formatSegment(stripped);
    }

    function label(key) {
        if (key === "fractional_signal") return "Alternate rate (1000/1001)";
        if (key === "requested_vblank_us" || key === "min_vblank_us") return "Requested vertical blanking (µs)";
        return key.replaceAll("_", " ").replace(/^[a-z]/, letter => letter.toUpperCase());
    }

    function download(blob, name) {
        const url = URL.createObjectURL(blob);
        const link = node("a");
        link.href = url;
        link.download = name;
        document.body.append(link);
        try {
            link.click();
        } finally {
            link.remove();
            window.setTimeout(() => URL.revokeObjectURL(url), 30000);
        }
    }

    api.dcmValues = coefficients => {
        const values = {};
        ["red", "green", "blue"].forEach((color, i) => {
            const [a3, a2] = coefficients[i];
            values[color + "_a3"] = (a3 / 100).toFixed(2);
            values[color + "_a2"] = (a2 / 100).toFixed(2);
        });
        return values;
    };

    const DESCRIPTOR_TAG_LABELS = {
        0xFF: "Monitor serial",
        0xFE: "Unspecified text",
        0xFD: "Display range limits",
        0xFC: "Monitor name",
        0xFB: "Color point data",
        0xFA: "Standard timing identifiers",
        0xF9: "Display color management",
        0xF8: "CVT timing codes",
        0xF7: "Established timings III",
        0x10: "Dummy descriptor",
    };

    api.baseDescriptorConflict = function (base, tag) {
        const slots = base.descriptors.flatMap((d, i) => d.tag === tag ? [i + 1] : []);
        if (slots.length < 2) return "";
        const hex = "0x" + tag.toString(16).toUpperCase().padStart(2, "0");
        const name = Object.hasOwn(DESCRIPTOR_TAG_LABELS, tag)
            ? `${DESCRIPTOR_TAG_LABELS[tag]} (${hex})`
            : `Descriptor ${hex}`;
        return `${name} appears in slots ${slots.join(", ")}. ` +
            "In Resolutions → Base EDID → Four descriptor slots, review the copies and remove extras before editing.";
    };

    // The same profile identifies a row when editing, restoring or confirming removal.
    api.audioProfile = item => {
        const rates = item.sample_rates_khz.length ? item.sample_rates_khz.join(", ") + " kHz" : "No sample rates";
        let label, caption;
        if (item.cru_channels != null) {
            const kind = item.format_code_extension == null ? "format 0" : "extension " + item.format_code_extension;
            label = "Other · " + kind + " · " + item.cru_channels + " ch (CRU)";
            caption = rates + " · Hex bytes " + item.raw.match(/../g).join(" ");
        } else {
            const fields = [item.codec_name];
            if (item.format_code_extension != null) fields.push("extension " + item.format_code_extension);
            if (item.format_flags != null) fields.push("flags 0x" + item.format_flags.toString(16).toUpperCase().padStart(2, "0"));
            if (item.profile != null) fields.push("profile " + item.profile);
            if (item.level != null) fields.push("level " + item.level);
            if (item.max_bitrate_kbps != null) fields.push(item.max_bitrate_kbps + " kbit/s");
            label = fields.join(" · ");
            caption = [item.max_channels ? item.max_channels + " channels" : null, rates,
                item.bit_depths.length ? item.bit_depths.join("/") + " bit" : null].filter(Boolean).join(" · ");
        }
        return {label, caption, description: label + " · " + caption};
    };

    api.isForumRecord = row => (row.tag === 3 && row.payload.startsWith("d85dc4")) ||
        (row.tag === 7 && row.payload.startsWith("79"));

    // Inspect unknown layouts without treating their decoded hints as editable fields.
    api.unsupportedVendor = function (row) {
        const d = row?.decoded;
        if (!d) return "";
        if (api.isForumRecord(row) && d.version !== 1) return "HDMI Forum version " + d.version;
        if (row.tag === 3 && row.payload.startsWith("1a0000") && d.version > 3)
            return "AMD FreeSync version " + d.version;
        if (row.tag === 7 && row.payload.startsWith("1146d000") && d.version !== 1)
            return "Dolby audio version " + d.version;
        if (row.tag === 7 && row.payload.startsWith("0146d000") && !d.profile)
            return "this Dolby Vision layout";
        return "";
    };

    // Whole-document limits visit physical and embedded CTA records. A row edit targets just one.
    api.limitRestrictions = function (doc) {
        const nextStep = " Open Expert → Extensions to inspect or repair this record.";
        const withNext = text => text ? (text.endsWith(".") ? text : text + ".") + nextStep : "";
        const reasons = (refresh, depth = refresh) => ({
            cap_refresh: withNext(refresh), set_vrr_goal: withNext(refresh), limit_color_depth: withNext(depth),
        });
        let refresh = "", depth = "";
        for (const {index, decoded} of doc.extensions) {
            for (const row of decoded?.records || decoded?.nested_cta_records || []) {
                if (row.error) {
                    return reasons(`Before setting limits, repair the CTA record in block ${index} at byte ${row.offset}. ${row.error}`);
                }
                const unsupported = api.unsupportedVendor(row);
                if (unsupported && api.isForumRecord(row)) {
                    refresh = depth = "Refresh and color depth limits are unavailable for " + unsupported + ".";
                } else if (!refresh && row.decoded?.freesync_supported) {
                    // AMD_DRM_MAX_LENGTH includes the OUI and excludes the CTA header. Payloads are hex.
                    const bytes = row.payload.length / 2;
                    if (bytes > 21) {
                        refresh = "Refresh limits are unavailable because Linux DRM ignores this " +
                            bytes + "-byte AMD FreeSync record.";
                    } else if (unsupported) {
                        refresh = "Refresh limits are unavailable for " + unsupported + ".";
                    }
                }
            }
        }
        return reasons(refresh, depth);
    };

    api.createWorkspaceUI = function ({run, notify, recall, toggleSections, historyChanged}) {
        const modal = byId("modal-root");
        const drawer = byId("history-drawer");
        const fields = byId("document-fields");
        const hex = byId("hex-viewer");
        const tip = byId("workspace-tooltip");
        const histories = new Map();
        let tipTarget = null;
        let tipShownAt = 0;
        let tipFromFocus = false;
        let byteNodes = [];
        let highlighted = [];
        let markedRow = null;
        let modalBusy = false;
        let alertHomeParent = null;
        let alertHomeNext = null;
        let preferences = {collapse: false, highlight: true, showInspector: true, showHex: false};
        const prefKey = "edid-wizard-display-prefs";

        function savePreferences() {
            try {
                let existing = {};
                try {
                    const parsed = JSON.parse(localStorage.getItem(prefKey) || "{}");
                    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) existing = parsed;
                } catch (_) { /* Replace unreadable storage with current preferences. */ }
                localStorage.setItem(prefKey, JSON.stringify({...existing, ...preferences}));
                return true;
            } catch (_) {
                return false;
            }
        }

        function syncPaneToggles() {
            document.body.classList.toggle("inspector-collapsed", !preferences.showInspector);
            document.body.classList.toggle("hex-collapsed", !preferences.showHex);
            const inspectorBtn = byId("toggle-inspector-btn");
            if (inspectorBtn) inspectorBtn.setAttribute("aria-pressed", String(preferences.showInspector));
            const hexBtn = byId("toggle-hex-btn");
            if (hexBtn) hexBtn.setAttribute("aria-pressed", String(preferences.showHex));
        }

        function placeTopAlert(banner) {
            if (!banner) return;
            if (!alertHomeParent && banner.parentNode) {
                alertHomeParent = banner.parentNode;
                alertHomeNext = banner.nextSibling;
            }
            const openDialogs = document.querySelectorAll("dialog[open]");
            const activeDialog = openDialogs.length ? openDialogs[openDialogs.length - 1] : null;
            if (activeDialog && !banner.hidden) {
                if (banner.parentNode !== activeDialog || activeDialog.firstElementChild !== banner) {
                    activeDialog.prepend(banner);
                }
                return;
            }
            const siteHeader = document.querySelector("header");
            if (siteHeader?.parentNode) {
                if (banner.parentNode !== siteHeader.parentNode || banner.previousElementSibling !== siteHeader) {
                    siteHeader.after(banner);
                }
            } else if (alertHomeParent && banner.parentNode !== alertHomeParent) {
                alertHomeParent.insertBefore(banner, alertHomeNext);
            }
        }

        function showTopAlert(message, level = "error") {
            const banner = byId("top-alert-banner");
            if (!banner || !message) return;
            if (!alertHomeParent && banner.parentNode) {
                alertHomeParent = banner.parentNode;
                alertHomeNext = banner.nextSibling;
            }
            const textEl = byId("top-alert-text");
            if (textEl) textEl.textContent = String(message);
            else banner.textContent = String(message);
            banner.dataset.level = level;
            banner.setAttribute("role", level === "info" ? "status" : "alert");
            banner.classList.remove("top-alert-error", "top-alert-warning", "top-alert-info");
            if (["error", "warning", "info"].includes(level)) banner.classList.add(`top-alert-${level}`);
            banner.hidden = false;
            placeTopAlert(banner);
        }

        function clearTopAlert() {
            const banner = byId("top-alert-banner");
            if (!banner) return;
            banner.hidden = true;
            const textEl = byId("top-alert-text");
            if (textEl) textEl.textContent = "";
            delete banner.dataset.level;
            banner.classList.remove("top-alert-error", "top-alert-warning", "top-alert-info");
            placeTopAlert(banner);
        }

        function syncTopAlertLocation() {
            const banner = byId("top-alert-banner");
            if (banner && !banner.hidden) placeTopAlert(banner);
        }

        try {
            const stored = JSON.parse(localStorage.getItem(prefKey) || "{}");
            for (const key of Object.keys(preferences)) {
                if (typeof stored?.[key] === "boolean") preferences[key] = stored[key];
            }
        } catch (_) { /* Preferences remain in memory when storage is unavailable. */ }

        function hideTip() {
            if (!tipTarget) return;
            const ids = (tipTarget.getAttribute("aria-describedby") || "").split(/\s+/).filter(id => id && id !== tip.id);
            if (ids.length) tipTarget.setAttribute("aria-describedby", ids.join(" "));
            else tipTarget.removeAttribute("aria-describedby");
            tip.hidden = true;
            if (tip.parentElement !== document.body) document.body.append(tip);
            tipTarget = null;
        }

        function positionTip(target) {
            const box = target.getBoundingClientRect();
            const left = Math.max(8, Math.min(box.left, innerWidth - tip.offsetWidth - 8));
            const below = box.bottom + 8;
            tip.style.left = left + "px";
            tip.style.top = (below + tip.offsetHeight < innerHeight ? below : Math.max(8, box.top - tip.offsetHeight - 8)) + "px";
        }

        function showTip(event) {
            const target = event.target.closest?.("[data-tooltip-key]");
            if (!target || target === tipTarget) return;
            hideTip();
            const key = target.dataset.tooltipKey;
            const info = key && Object.hasOwn(window.TOOLTIPS || {}, key) ? window.TOOLTIPS[key] : null;
            if (!info?.description) return;
            const ids = (target.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
            target.setAttribute("aria-describedby", [...new Set([...ids, tip.id])].join(" "));
            tipTarget = target;
            tipFromFocus = event.type === "focusin";
            tipShownAt = Date.now();
            tip.replaceChildren(node("b", info.label), node("p", info.description));
            if (info.impact) tip.append(node("p", info.impact));
            const container = target.closest("dialog") || document.body;
            container.append(tip);
            tip.hidden = false;
            positionTip(target);
        }

        function dialog({title, message, content, actions, wide = false, error = false, signal, protectBackdrop}) {
            if (signal?.aborted) return Promise.resolve(null);
            if (modalBusy) return Promise.reject(new Error("Finish the open dialog before starting another action."));
            hideTip();
            const body = byId("modal-body");
            const footer = byId("modal-footer");
            const guardBackdrop = protectBackdrop ?? Boolean(actions && actions.length > 1);
            byId("modal-title").textContent = title;
            modal.classList.toggle("modal-dialog--diff", wide);
            modal.setAttribute("role", error ? "alertdialog" : "dialog");
            modal.dataset.protectBackdrop = guardBackdrop ? "true" : "false";
            body.replaceChildren();
            footer.replaceChildren();
            if (message) body.append(node("p", message, "workspace-message"));
            if (content) body.append(content);
            return new Promise((resolve, reject) => {
                let choice = null;
                const dismiss = () => modal.close();
                const finished = () => {
                    signal?.removeEventListener("abort", dismiss);
                    modalBusy = false;
                    delete modal.dataset.protectBackdrop;
                    hideTip();
                    body.replaceChildren();
                    footer.replaceChildren();
                    syncTopAlertLocation();
                    resolve(signal?.aborted ? null : choice);
                };
                for (const action of actions?.length ? actions : [{label: "Close", value: null}]) {
                    const control = button(action.label, () => {
                        if (!modal.open || control.disabled) return;
                        choice = action.value;
                        modal.close();
                    }, "mod-btn " + (action.danger ? "mod-btn-write" : action.value ? "mod-btn-primary" : "mod-btn-secondary"));
                    if (action.id) control.id = action.id;
                    if (action.disabled) control.disabled = true;
                    footer.append(control);
                }
                modal.addEventListener("close", finished, {once: true});
                signal?.addEventListener("abort", dismiss, {once: true});
                try {
                    modal.showModal();
                    modalBusy = true;
                    syncTopAlertLocation();
                    body.scrollTop = 0;
                    byId("modal-close").focus({preventScroll: true});
                } catch (reason) {
                    modal.removeEventListener("close", finished);
                    signal?.removeEventListener("abort", dismiss);
                    delete modal.dataset.protectBackdrop;
                    reject(reason);
                }
            });
        }

        function renderReview(data, digestPrefix = "") {
            const block = node("div", null, "workspace-review");
            const review = data.review;
            const polkitAvailable = Boolean(api.workspace?.getCapabilities?.()?.polkit_available);
            const techEntries = [
                [`${digestPrefix}Size`, data.size_bytes != null ? `${data.size_bytes} bytes` : "", false],
                [`${digestPrefix}SHA-256`, review.sha256, true],
            ];
            if (review.original_sha256 && review.original_sha256 !== review.sha256) {
                techEntries.push(["Original SHA-256", review.original_sha256, true]);
            }
            block.append(renderTechnicalDetails(techEntries, {
                open: !polkitAvailable,
                summary: "Technical details & checksums",
            }));

            const shown = new Set();
            const collect = items => {
                const kept = [];
                for (const item of Array.isArray(items) ? items : []) {
                    const parts = issueParts(item);
                    if (!parts.core || shown.has(parts.core) || shown.has(parts.display)) continue;
                    shown.add(parts.core);
                    shown.add(parts.display);
                    kept.push(parts.display);
                }
                return kept;
            };
            const addTier = (heading, items, sectionClass, {note: noteText = "", badgeText = "", badgeClass = ""} = {}) => {
                if (!items.length) return;
                const sectionEl = node("section", null, `review-section ${sectionClass}`);
                const titleEl = node("h4", heading);
                if (badgeText) {
                    titleEl.append(" ", node("span", badgeText, `status-badge ${badgeClass}`));
                }
                sectionEl.append(titleEl);
                if (noteText) sectionEl.append(node("p", noteText, "review-section-note"));
                const list = node("ul");
                for (const text of items) list.append(node("li", text));
                sectionEl.append(list);
                block.append(sectionEl);
            };

            const isExperimental = Boolean(
                review.can_experimental_activate && !review.can_activate && !review.replacement_id
            );
            addTier(
                "Cannot keep as draft",
                collect(review.draft_errors),
                "review-section-draft workspace-warning",
                {note: "Saving a draft is blocked until these issues are resolved."},
            );
            if (isExperimental) {
                addTier(
                    "Experimental hardware settings (requires confirmation to test or install)",
                    collect(review.experimental_issues),
                    "review-section-trial",
                    {
                        note: "These settings go beyond standard EDID safety checks. Confirm the checkbox when testing on display (auto-reverts if unconfirmed) or installing.",
                        badgeText: "Experimental",
                        badgeClass: "badge-warn",
                    },
                );
                addTier(
                    "Display use blocked",
                    collect(review.hard_blocking_errors),
                    "review-section-export workspace-warning",
                );
            } else {
                addTier(
                    "File export blocked (offline draft still available) — Display use blocked",
                    collect(review.errors),
                    "review-section-export workspace-warning",
                );
                addTier(
                    review.replacement_id
                        ? "Use Review installation to replace the active override (direct live test blocked)"
                        : "Display use blocked (file export still available)",
                    collect(review.activation_errors),
                    "review-section-activation workspace-warning",
                );
            }
            const trialItems = collect(review.trial_confirmable_issues);
            addTier(
                "Requires supervised live trial check",
                trialItems,
                "review-section-trial",
                {
                    note: review.ok_for_supervised_trial
                        ? (isExperimental
                            ? "Classified as experimental / trial-confirmable; confirm the checkbox when testing or installing (auto-reverts if unconfirmed)."
                            : "Export as a file or resolve the blocking errors above.")
                        : "",
                    badgeText: "Supervised trial",
                    badgeClass: "badge-warn",
                },
            );
            addTier(
                "Signal stress errors",
                collect(review.signal_stress_errors),
                "review-section-activation workspace-warning",
                {badgeText: "Error", badgeClass: "badge-error"},
            );
            addTier(
                "Signal stress warnings",
                collect(review.signal_stress_warnings),
                "review-section-trial",
                {badgeText: "Warning", badgeClass: "badge-warn"},
            );

            const profileWarnings = [
                ...(Array.isArray(review.export_issues) ? review.export_issues : []),
                ...(Array.isArray(review.activation_issues) ? review.activation_issues : []),
            ].filter(item => item && item.tier === "spec_profile");
            const combinedNewWarnings = [
                ...(Array.isArray(review.new_warnings) ? review.new_warnings : []),
                ...profileWarnings,
            ];
            // Warnings are deduplicated against all blocking, trial-confirmable, and stress tiers above.
            for (const [title, warnings, expanded] of [
                ["New warnings", combinedNewWarnings, true],
                ["Warnings from the original", review.existing_warnings, false],
            ]) {
                const messages = collect(warnings);
                if (!messages.length) continue;
                const details = node("details");
                details.open = expanded;
                details.append(node("summary", `${title} (${messages.length})`));
                const list = node("ul", null, expanded ? "workspace-warning" : null);
                for (const item of messages) list.append(node("li", item));
                details.append(list);
                block.append(details);
            }
            return block;
        }

        function comparison(data, diff, digestPrefix) {
            const wrapper = node("div", null, "diff-modal-content");
            if (data) {
                const note = savedPropertyNote(data);
                if (note) wrapper.append(note);
                wrapper.append(renderReview(data, digestPrefix));
            }
            const count = diff.total_byte_changes;
            wrapper.append(node("h3", `${count} changed byte${count === 1 ? "" : "s"} · ${diff.total_field_changes} field${diff.total_field_changes === 1 ? "" : "s"}`));
            const visible = diff.field_diffs.filter(field => !/(^|\.)(raw|raw_payload)$/.test(field.field));
            if (visible.length) {
                const table = node("table", null, "diff-table");
                const head = table.createTHead().insertRow();
                for (const title of ["Field", "Before", "After"]) head.append(node("th", title));
                const body = table.createTBody();
                for (const field of visible) {
                    const row = body.insertRow();
                    row.className = "diff-row-changed";
                    const name = node("th", formatFieldLabel(field.field), "diff-field");
                    name.scope = "row";
                    name.title = field.field;
                    const key = resolveDiffTooltipKey(field.field);
                    if (key) {
                        const help = node("span", " ⓘ", "diff-field-info");
                        help.dataset.tooltipKey = key;
                        help.tabIndex = 0;
                        help.setAttribute("role", "img");
                        help.setAttribute("aria-label", "Field information");
                        name.append(help);
                    }
                    row.append(name, node("td", formatDiffValue(field.original), "diff-before"),
                        node("td", formatDiffValue(field.modified), "diff-after"));
                }
                wrapper.append(table);
            }
            if (count) {
                const details = node("details", null, "diff-byte-dump");
                details.append(node("summary", "See every changed byte"));
                const dump = node("pre", null, "diff-byte-pane");
                dump.textContent = diff.byte_changes.map(item =>
                    `${item.offset}  ${readable(item.original)} → ${readable(item.modified)}`
                ).join("\n");
                details.append(dump);
                wrapper.append(details);
            }
            return wrapper;
        }

        function savedPropertyNote(data) {
            const saved = data.excludedProperties;
            if (!saved || !Object.keys(saved).length) return null;
            const values = [];
            if (saved.range) {
                const [vMin, vMax, hMin, hMax, clock] = saved.range.value;
                values.push(vMin+"–"+vMax+" Hz, "+hMin+"–"+hMax+" kHz, "+clock+" MHz");
            }
            if (saved.name) values.push("Name · "+saved.name.value);
            if (saved.serial) values.push("Text serial · "+saved.serial.value);
            return node("p", "Kept in this tab only · " + values.join(" / "));
        }

        async function showPreview(preview, fileName) {
            const {changed, resetNotice} = preview;
            const applicable = changed && preview.data.review.can_draft;
            const {valid_export, replacement_id} = preview.data.review;
            const label = valid_export || replacement_id ? "Apply changes" : "Keep as offline draft";
            const content = comparison(preview.data, preview.data.diff);
            if (fileName) {
                content.prepend(node("p", fileName),
                    node("p", "Display read · SHA-256 " + preview.origin.original_sha256, "workspace-digest"));
            }
            if (preview.overallDiff && preview.overallDiff !== preview.data.diff) {
                const details = node("details");
                details.append(node("summary", "Compare all changes with the original"),
                    comparison(null, preview.overallDiff));
                content.append(details);
            }
            const value = await dialog({
                title: fileName ? "Compare with " + preview.origin.connector :
                    changed ? "Review pending changes" : "Current EDID",
                message: resetNotice || (changed ? "Apply updates the browser copy only." :
                    "No pending changes to apply."),
                content, wide: true, actions: applicable ? [
                    {label: "Cancel", value: null},
                    {label, value: "apply", id: "diff-apply-btn"},
                ] : undefined,
            });
            return value === "apply";
        }

        function defaultSummary(indices, count, format) {
            // INF omits the entire keyed row, including interior defaults.
            let last = format === "inf" ? 0 : count;
            while (indices.includes(last)) last--;
            return indices.map(index => "Block " + index +
                (index > last ? " will be omitted." : " will be blank.")).join(" ") +
                (indices.some(index => index <= last) ? " Each blank block contains 128 zero bytes." : "") +
                (format === "cru-bin" ? ` The partial BIN contains ${(last + 1) * 128} bytes.` : "");
        }

        function extensionDefaults(content, data, format, draft) {
            const eligible = data.review.default_extension_indices;
            if (!data.review.valid_export || !eligible?.length) return () => [];
            const panel = node("fieldset");
            panel.id = "mod-export-defaults";
            const instructions = node("p");
            panel.append(node("legend", "Use original extensions in CRU"), instructions);
            const boxes = new Map();
            for (const {index, name} of data.document.extensions) {
                if (!eligible.includes(index)) continue;
                const input = node("input");
                input.type = "checkbox";
                input.id = "mod-export-default-" + index;
                const label = node("label", null, "workspace-option");
                label.append(input, " Block " + index + " · " + name);
                panel.append(label);
                boxes.set(index, input);
            }
            const status = node("p", null, "workspace-warning");
            status.setAttribute("role", "status");
            panel.append(status);
            content.append(panel);

            const selected = () => panel.hidden ? [] : [...boxes].filter(([, box]) => box.checked).map(([i]) => i);
            const update = event => {
                const binary = format.value === "cru-bin";
                if (binary) draft.checked = false;
                draft.disabled = binary || !data.review.can_draft;
                instructions.textContent = binary ?
                    "Choose at least one unchanged extension. This offline CRU file cannot be installed on Linux. " +
                    "Choose Binary (.bin) for a complete EDID." :
                    "Use unchanged blocks from the matching original. Leave all clear for a complete file.";
                panel.hidden = draft.checked || !(binary || ["dat", "txt", "csv", "inf"].includes(format.value));
                if (panel.hidden || event?.target === format) {
                    for (const input of boxes.values()) input.checked = false;
                }
                const indices = selected();
                status.hidden = !indices.length;
                status.textContent = defaultSummary(indices, data.document.extensions.length, format.value) +
                    ` To reopen this partial ${binary ? "BIN" : format.value.toUpperCase()} file, ` +
                    "load the matching original and choose Resolve defaults. " +
                    "CRU leaves these blocks to the Windows driver and may rewrite other fields. " +
                    "Keep the original and the complete EDID.";
            };
            for (const control of [format, draft, panel]) control.addEventListener("change", update);
            update();
            return selected;
        }

        function defaultTemplate(content, ordinary, data, formats) {
            const {extensions, extension_override, base} = data.document;
            const count = extensions.length;
            if (!document.body.classList.contains("expert-mode") || !data.review.can_draft || count > 7)
                return () => null;
            const enable = node("input");
            enable.type = "checkbox";
            enable.id = "mod-export-template";
            const label = node("label", null, "workspace-option");
            label.append(enable, " Save an offline CRU template");
            const panel = node("fieldset");
            panel.id = "mod-template-settings";
            panel.hidden = true;
            panel.append(node("legend", "Incomplete CRU template"),
                node("p", "This file cannot be installed on Linux. You need a matching original with the same " +
                    "identity, date and every missing block. Open that original and choose Resolve defaults. " +
                    "If the original is unavailable or incompatible, the template cannot be completed.", "workspace-warning"));
            const format = node("select"), end = node("select");
            format.id = "mod-template-format";
            format.add(new Option("CRU template binary (.bin)", "cru-bin"));
            for (const key of ["dat", "txt", "csv", "inf"]) format.add(new Option(formats[key], key));
            end.id = "mod-template-blocks";
            end.add(new Option(count ? "None · keep the current count" : "Choose new blocks…", ""));
            end.disabled = count === 7;
            for (let i = count + 1; i <= 7; i++) {
                const name = i === count + 1 ? "Block " + i : `Blocks ${count + 1}–${i}`;
                end.add(new Option(name, String(i)));
            }
            for (const [title, control] of [["Template format ", format], ["New default blocks ", end]]) {
                const caption = node("label", title, "workspace-option");
                caption.append(control);
                panel.append(caption);
            }
            const hdmi = extension_override != null;
            const mapped = extensions[0]?.tag === 240;
            if (hdmi && count > 1) panel.append(node("p", "Block 1 stays in the file to carry the HDMI extension count."));
            if (count) panel.append(node("p", "Omitting a block leaves out all edits to that block. " +
                "It keeps its position and will come from the original when you resolve the template."));
            const existing = new Map();
            for (const {index, name} of extensions) {
                if (hdmi && count > 1 && index === 1) continue;
                const box = node("input");
                box.type = "checkbox";
                box.id = "mod-template-default-" + index;
                const row = node("label", null, "workspace-option");
                row.append(box, " Omit current block " + index + " · " + name + " and use the original");
                panel.append(row);
                existing.set(index, box);
            }
            const status = node("p", null, "workspace-warning");
            status.setAttribute("role", "status");
            panel.append(status);
            content.append(label, panel);
            const declared = () => Number(end.value) || count;
            const problem = () => {
                const omitFirst = existing.get(1)?.checked;
                if (hdmi && declared() > 1 && omitFirst)
                    return "Keep block 1 to carry the HDMI extension count.";
                const needsMap = base.edid_revision === 3 && declared() > 1;
                if (!hdmi && count && !omitFirst && (mapped ? declared() > count : needsMap))
                    return "Omit block 1 so the matching original supplies the block map.";
                return "";
            };
            const selected = () => {
                if (!enable.checked) return null;
                const slots = [];
                if (!problem()) {
                    for (const [index, box] of existing) if (box.checked) slots.push(index);
                    for (let i = count + 1; i <= declared(); i++) slots.push(i);
                }
                return {format: format.value, draft: true, template_extensions: slots};
            };
            enable.addEventListener("change", () => {
                ordinary.hidden = enable.checked;
                panel.hidden = !enable.checked;
                end.value = "";
                for (const box of existing.values()) box.checked = false;
                status.textContent = "";
            });
            panel.addEventListener("change", () => {
                const slots = selected()?.template_extensions;
                const total = declared();
                status.textContent = slots?.length ?
                    `The template declares ${total} extension block${total === 1 ? "" : "s"}. ` +
                    defaultSummary(slots, total, format.value) : problem();
            });
            return selected;
        }

        async function chooseExport(preview) {
            const {data} = preview;
            const review = data.review;
            const content = node("div");
            const select = node("select");
            select.id = "mod-export-format";
            const formats = {bin: "Binary (.bin)", dat: "Phoenix (.dat)", txt: "Text (.txt)",
                csv: "CSV (.csv)", inf: "Monitor INF (.inf)", hex: "Hexadecimal (.hex)"};
            for (const [value, name] of Object.entries(formats)) select.add(new Option(name, value));
            if (review.valid_export && review.default_extension_indices?.length)
                select.add(new Option("CRU partial binary (.bin)", "cru-bin"));
            const prompt = node("label", "File format ");
            prompt.htmlFor = select.id;
            prompt.append(select);
            const ordinary = node("div");
            ordinary.append(prompt);
            content.append(node("p",
                "Keep this file private. It may contain a serial number or other display identifiers."), ordinary);
            const draft = node("input");
            draft.type = "checkbox";
            draft.id = "mod-export-draft";
            draft.disabled = !review.can_draft;
            const warning = node("label", null, "workspace-draft-label");
            warning.append(draft, " Save an offline draft. This does not establish compatibility with a display.");
            ordinary.append(warning);
            let expBox = null;
            if (!review.valid_export && review.can_experimental_activate) {
                expBox = node("input");
                expBox.type = "checkbox";
                expBox.id = "mod-export-experimental";
                const expLabel = node("label", null, "workspace-draft-label");
                expLabel.append(expBox, " Export with experimental hardware settings (exceeds standard EDID limits)");
                ordinary.append(expLabel);
                draft.addEventListener("change", () => {
                    if (draft.checked) expBox.checked = false;
                });
                expBox.addEventListener("change", () => {
                    if (expBox.checked) draft.checked = false;
                });
            }
            const cruBox = node("div", null, "export-cru-panel");
            const selectedDefaults = extensionDefaults(cruBox, data, select, draft);
            if (!review.valid_export && review.can_draft && !review.can_experimental_activate) {
                ordinary.append(node("p", "Only a draft can be saved. Select the checkbox to acknowledge the warning.",
                    "workspace-warning"));
            }
            const template = defaultTemplate(cruBox, ordinary, data, formats);
            const organizerCru = api.organizer?.cruExportActions?.() || null;
            if (organizerCru) cruBox.append(organizerCru);
            let cruDetails = null;
            if (cruBox.childNodes.length) {
                cruDetails = node("details", null, "export-cru-details");
                cruDetails.append(node("summary", "CRU files, templates & extension export"), cruBox);
                content.append(cruDetails);
            }
            content.append(comparison(data, preview.overallDiff, "Complete EDID · "));
            const modalResult = dialog({
                title: "Review export", content, wide: true,
                message: "Size and hash cover the complete EDID before encoding. Your edits stay in the browser.",
                actions: [
                    {label: "Cancel", value: null},
                    {label: "Download", value: "download", id: "export-download", disabled: !review.valid_export},
                ],
            });
            content.addEventListener("change", event => {
                const partial = template();
                if (!partial && event.target === select && select.value === "cru-bin" && cruDetails) {
                    cruDetails.open = true;
                }
                const action = byId("export-download");
                action.textContent = partial ? "Download template" : "Download";
                action.disabled = partial ? !partial.template_extensions.length :
                    select.value === "cru-bin" ? !selectedDefaults().length :
                    draft.checked ? !review.can_draft :
                    expBox?.checked ? !review.can_experimental_activate :
                    !review.valid_export;
            });
            if (await modalResult !== "download") return null;
            const partial = template();
            if (partial) return partial.template_extensions.length ? partial : null;
            const options = {format: select.value, draft: draft.checked};
            if (!draft.checked && expBox?.checked) options.allow_experimental = true;
            const indices = selectedDefaults();
            if (indices.length) options.default_extensions = indices;
            return options;
        }

        function mark(row = null, scroll = false) {
            if (!preferences.highlight) row = null;
            if (row !== markedRow) {
                for (const item of highlighted) item.classList.remove("byte-focus");
                markedRow = row;
                highlighted = row ? byteNodes.slice(Number(row.dataset.start), Number(row.dataset.end) + 1) : [];
                for (const item of highlighted) item.classList.add("byte-focus");
            }
            if (scroll) highlighted[0]?.scrollIntoView({block: "nearest", inline: "nearest"});
        }

        function renderHex(snapshot) {
            const raw = snapshot.data.edid_hex;
            const original = snapshot.original_hex;
            const fragment = document.createDocumentFragment();
            for (let index = 0; index < raw.length / 2; index += 16) {
                const line = node("div", null, "workspace-hex-line");
                const offset = node("span", index.toString(16).toUpperCase().padStart(4, "0") + " ", "hex-offset");
                const group = node("span", null, "hex-bytes");
                let ascii = "";
                for (let j = index; j < Math.min(index + 16, raw.length / 2); j++) {
                    const pair = raw.slice(j * 2, j * 2 + 2);
                    const span = node("span", pair.toUpperCase());
                    const value = Number.parseInt(pair, 16);
                    ascii += value >= 32 && value < 127 ? String.fromCharCode(value) : ".";
                    if (pair !== original.slice(j * 2, j * 2 + 2)) span.classList.add("diff-byte-diff");
                    span.dataset.offset = String(j);
                    byteNodes.push(span);
                    group.append(span, " ");
                }
                offset.dataset.next = (index + 8).toString(16).toUpperCase().padStart(4, "0");
                const characters = node("span", null, "hex-ascii");
                characters.append(node("span", ascii.slice(0, 8)), node("span", ascii.slice(8)));
                line.append(offset, group, characters);
                fragment.append(line);
            }
            hex.replaceChildren(fragment);
        }

        function section(container, title, open = false) {
            const panel = node("details", null, "workspace-section");
            panel.open = open && !preferences.collapse;
            panel.append(node("summary", title));
            container.append(panel);
            return panel;
        }

        function addFields(container, entries, ranges, fallback) {
            const table = node("table", null, "field-table");
            const body = table.createTBody();
            const groups = [];
            for (const [name, value] of Object.entries(entries)) {
                if (["raw", "raw_payload", "parse_warnings", "issues", "records"].includes(name) || value == null) continue;
                if (typeof value === "object") {
                    if (Object.keys(value).length) groups.push([name, value]);
                    continue;
                }
                const row = body.insertRow();
                const heading = node("th", label(name));
                heading.scope = "row";
                row.append(heading, node("td", readable(value)));
                const range = ranges[name] || fallback;
                if (range) {
                    row.tabIndex = 0;
                    row.dataset.start = range.start;
                    row.dataset.end = range.end;
                    row.title = `Byte offsets ${range.start}–${range.end}`;
                }
            }
            if (body.rows.length) container.append(table);
            for (const [name, value] of groups) {
                if (name === "dcm_coefficients") {
                    const values = api.dcmValues(value);
                    const offsets = {};
                    Object.keys(values).forEach((key, i) => {
                        const start = fallback.start + 6 + i * 2;
                        offsets[key] = {start, end: start + 1};
                    });
                    addFields(section(container, "Display color management"), values, offsets);
                    continue;
                }
                const summary = Array.isArray(value) ? `${label(name)} (${value.length})` : label(name);
                const nested = section(container, summary);
                if (Array.isArray(value)) {
                    value.forEach((item, i) => {
                        if (item && typeof item === "object") {
                            const group = section(nested, `Item ${i + 1}`);
                            addFields(group, item, {}, ranges[name]?.[i] || fallback);
                        } else nested.append(node("p", readable(item)));
                    });
                } else addFields(nested, value, ranges, ranges[name] || fallback);
            }
        }

        function standardRanges(timings, block = 0) {
            // The parser skips empty and invalid slots. A row's list index can differ from its wire slot.
            return timings.map(({offset}) => ({start: block + offset, end: block + offset + 1}));
        }

        function display(snapshot, loading = false) {
            hideTip();
            if (drawer.open) drawer.close();
            mark();
            byteNodes = [];
            if (!snapshot) {
                fields.replaceChildren(node("p", loading ? "Reading EDID…" :
                    "Read a display or open a file above to inspect its details.", "placeholder"));
                hex.replaceChildren(node("p", loading ? "Loading display bytes…" :
                    "Read a display or open a file above to view raw bytes.", "placeholder"));
                return;
            }
            const {data} = snapshot;
            const fragment = document.createDocumentFragment();
            const doc = data.document;
            const base = doc.base;
            fragment.append(node("h3", doc.display_name || base.monitor_name || `${base.manufacturer_id} · ${base.model_code}`),
                node("p", `${data.size_bytes} bytes · ${data.block_count} blocks`));
            if (doc.extension_override != null && doc.extension_override !== base.extension_count) {
                fragment.append(node("p", "The HDMI Forum extension count override (HF-EEODB) changes the count " +
                    `from ${base.extension_count} to ${doc.extension_override}.`));
            }
            const product = doc.product_information;
            if (product?.identifier) {
                const source = product.name ? " · This name takes precedence over the base monitor name." : "";
                fragment.append(node("p", "CTA product information · IEEE " + product.identifier + source));
            }
            if (data.warnings.length) {
                const list = section(fragment, `Warnings (${data.warnings.length})`, true);
                list.open = true;
                for (const warning of data.warnings) list.append(node("p", warning, "workspace-warning"));
            }
            const r = data.field_byte_ranges;
            const range = {
                manufacturer_id: r.Manufacturer, model_code: r["Model Code"], serial_number: r.Serial,
                edid_version: r["EDID Version"], edid_revision: r["EDID Version"], video_input: r["Video Input"],
                manufacture_week: r["Manufacture Date"], manufacture_year: r["Manufacture Date"],
                screen_width_cm: r["Screen Size"], screen_height_cm: r["Screen Size"], gamma: r.Gamma,
                chromaticity: r.Chromaticity, checksum: r.Checksum, extension_count: r["Extension Count"],
                standard_timings: standardRanges(base.standard_timings),
                additional_standard_timings: standardRanges(base.additional_standard_timings),
            };
            // The parser exposes the first name, serial and limits, then keeps repeats in other_descriptors.
            const aliases = {0xfc: "monitor_name", 0xfd: "display_range_limits", 0xff: "monitor_serial"};
            range.detailed_timings = [];
            range.other_descriptors = [];
            range.descriptors = base.descriptors.map((descriptor, i) => {
                const start = 54 + i * 18;
                const span = {start, end: start + 17};
                const key = aliases[descriptor.tag];
                if (descriptor.tag == null) range.detailed_timings.push(span);
                else if (key && !range[key] && base[key] != null) range[key] = span;
                else range.other_descriptors.push(span);
                return span;
            });
            addFields(section(fragment, "Base block", true), base, range);
            for (const ext of doc.extensions) {
                const group = section(fragment, `Extension ${ext.index} · ${ext.name}`);
                const block = ext.index * 128;
                const span = {start: block, end: block + 127};
                if (ext.dpvl_fields) {
                    const values = {}, ranges = {};
                    for (const [key, [value, start, end]] of Object.entries(ext.dpvl_fields)) {
                        values[key] = value;
                        ranges[key] = {start: block + start, end: block + end};
                    }
                    addFields(group, values, ranges);
                    continue;
                }
                const {brightness_ranges = [], ...decoded} = ext.decoded ||
                    {error: ext.error || "Preserved as raw bytes"};
                const extensionRanges = decoded.standard_timings
                    ? {standard_timings: standardRanges(decoded.standard_timings, block)} : {};
                if (ext.tag === 0x70 && decoded.eotfs) {
                    // The singular field aliases the last decoded transfer record.
                    delete decoded.eotf;
                    delete decoded.eotfs;
                    for (const record of ext.records) {
                        if (record.tag !== 0x0e || !record.summary) continue;
                        const heading = `Transfer curves · Record ${record.index}`;
                        const start = block + record.offset;
                        decoded[heading] = record.summary;
                        extensionRanges[heading] = {start, end: start + record.size - 1};
                    }
                }
                addFields(group, decoded, extensionRanges, span);
                for (const item of brightness_ranges) {
                    const record = ext.records[item.record_index];
                    const values = {};
                    const ranges = {};
                    for (const [offset, heading, value] of [
                        [3, "Minimum SDR luminance (full coverage, cd/m²)", item.min_sdr_luminance],
                        [5, "Maximum suggested SDR luminance (full coverage, cd/m²)", item.max_suggested_sdr_luminance],
                        [7, "Maximum boost SDR luminance (cd/m²)", item.max_boost_sdr_luminance],
                    ]) {
                        values[heading] = value ?? "unspecified";
                        if (record?.tag === 0x2e) {
                            const start = block + record.offset + offset;
                            ranges[heading] = {start, end: start + 1};
                        }
                    }
                    addFields(section(group, `SDR brightness · Record ${item.record_index}`), values, ranges, span);
                }
            }
            const inventory = section(fragment, `Mode inventory (${doc.modes.length})`);
            for (const mode of doc.modes) {
                const heading = [mode.signal?.label, mode.source].filter(Boolean).join(" · ") || "Timing";
                addFields(section(inventory, heading), mode, {});
            }
            for (const problem of doc.unresolved) inventory.append(node("p", readable(problem), "workspace-warning"));
            fields.replaceChildren(fragment);
            renderHex(snapshot);
        }

        function remember(snapshot, operations, diff = null) {
            const opTitles = [...new Set((Array.isArray(operations) ? operations : [])
                .map(op => formatOperationLabel(op?.type)).filter(Boolean))];
            const fieldDiffs = (diff || snapshot?.data?.diff)?.field_diffs;
            const visibleFields = Array.isArray(fieldDiffs)
                ? fieldDiffs.filter(field => field?.field && !/(^|\.)(raw|raw_payload)$/.test(field.field))
                : [];
            const fieldLabels = visibleFields.slice(0, 3).map(field => formatFieldLabel(field.field)).filter(Boolean);
            const overflow = visibleFields.length > 3 ? ` +${visibleFields.length - 3} more` : "";
            const fieldText = fieldLabels.length ? fieldLabels.join(", ") + overflow : "";
            let title = "";
            if (opTitles.length && fieldText) title = `${opTitles.join(", ")} — ${fieldText}`;
            else title = opTitles.join(", ") || fieldText || "Reviewed copy";
            const history = histories.get(snapshot.key) || [];
            history.unshift({
                title,
                rawFields: visibleFields.slice(0, 3).map(field => field.field),
                time: new Date().toLocaleTimeString(),
                edid_hex: snapshot.data.edid_hex,
                blockOrigins: snapshot.data.blockOrigins,
                excludedProperties: snapshot.data.excludedProperties,
            });
            history.length = Math.min(history.length, 10);
            histories.set(snapshot.key, history);
            historyChanged();
        }

        async function undoLast(snapshot) {
            const target = snapshot || api.workspace?.snapshot?.();
            if (!target) return false;
            const entries = histories.get(target.key) || [];
            if (!entries.length) return false;
            if (api.workspace?.hasPending?.()) {
                notify("Apply or reset pending edits before undoing the last edit.", "warning");
                return false;
            }
            return recall(target, entries[0]);
        }

        function showHistory(snapshot) {
            if (!snapshot) throw new Error("Read a display or open a file first.");
            const entries = histories.get(snapshot.key) || [];
            const pending = Boolean(api.workspace?.hasPending?.());
            byId("history-drawer-connector").textContent = snapshot.origin.connector || "this file";
            const list = byId("history-drawer-list");
            list.replaceChildren();
            if (pending) {
                const warning = node("p",
                    "Apply or reset pending edits before restoring a previous copy.",
                    "workspace-warning history-pending-note");
                warning.setAttribute("role", "status");
                list.append(warning);
            }
            if (!entries.length) {
                list.append(node("p", "No applied edits for this source yet.", "mod-empty"));
            } else {
                const undoBtn = button("Undo last edit", () => {
                    if (pending) return;
                    drawer.close();
                    run(() => undoLast(snapshot));
                }, "mod-btn mod-btn-primary history-undo-last");
                undoBtn.id = "history-undo-last-btn";
                undoBtn.disabled = pending;
                list.append(undoBtn);
            }
            for (const entry of entries) {
                const card = node("article", null, "history-entry");
                const heading = node("h3", entry.title, "history-entry-summary");
                if (entry.rawFields?.length) heading.title = entry.rawFields.join(", ");
                card.append(heading, node("p", entry.time, "history-entry-ts"));
                const note = savedPropertyNote(entry);
                if (note) card.append(note);
                const view = node("details");
                view.append(node("summary", "View bytes"),
                    node("pre", entry.edid_hex.match(/.{1,32}/g).join("\n"), "history-hex-dump"));
                const actions = node("div", null, "history-entry-actions");
                const restoreBtn = button("Review and restore", () => {
                    if (pending) return;
                    drawer.close();
                    run(() => recall(snapshot, entry));
                });
                restoreBtn.disabled = pending;
                actions.append(restoreBtn, button("Remove", () => {
                    entries.splice(entries.indexOf(entry), 1);
                    if (!entries.length) histories.delete(snapshot.key);
                    historyChanged();
                    showHistory(snapshot);
                    byId("history-drawer-close").focus();
                }));
                card.append(view, actions);
                list.append(card);
            }
            if (!drawer.open) {
                drawer.showModal();
                syncTopAlertLocation();
            }
        }

        async function settings() {
            const group = node("div");
            const inputs = {};
            for (const [key, title] of Object.entries({
                collapse: "Initially collapse detailed sections", highlight: "Highlight bytes for selected fields",
            })) {
                const row = node("label", null, "workspace-option");
                const input = node("input");
                input.type = "checkbox";
                input.checked = preferences[key];
                inputs[key] = input;
                row.append(input, " ", title);
                group.append(row);
            }
            const selected = await dialog({title: "Display settings", content: group, actions: [
                {label: "Cancel", value: null}, {label: "Save", value: "save"},
            ]});
            if (selected !== "save") return;
            preferences = {...preferences, collapse: inputs.collapse.checked, highlight: inputs.highlight.checked};
            toggleSections(preferences.collapse);
            if (!preferences.highlight) mark();
            // An operation can fail while Settings owns the dialog. Leave its recovery steps visible.
            if (savePreferences()) {
                notify("Display settings saved.", "info", {preserveAlert: true});
            } else {
                notify("Storage is unavailable. Settings will last until you reload.", "warning", {preserveAlert: true});
            }
        }

        function init() {
            byId("toggle-inspector-btn")?.addEventListener("click", () => {
                preferences.showInspector = !preferences.showInspector;
                syncPaneToggles();
                savePreferences();
            });
            byId("toggle-hex-btn")?.addEventListener("click", () => {
                preferences.showHex = !preferences.showHex;
                syncPaneToggles();
                savePreferences();
            });
            syncPaneToggles();
            const dismiss = byId("top-alert-dismiss");
            if (dismiss) dismiss.addEventListener("click", clearTopAlert);
            byId("modal-close").addEventListener("click", () => modal.close());
            byId("history-drawer-close").addEventListener("click", () => drawer.close());
            drawer.addEventListener("close", () => {
                drawer.classList.remove("open");
                syncTopAlertLocation();
            });
            document.addEventListener("close", event => {
                if (event.target?.tagName === "DIALOG") syncTopAlertLocation();
            }, true);
            for (const panel of [modal, drawer]) {
                panel.addEventListener("click", event => {
                    if (event.target !== panel) return;
                    if (panel === modal && modal.dataset.protectBackdrop === "true") return;
                    const box = panel.getBoundingClientRect();
                    if (event.clientX < box.left || event.clientX > box.right ||
                        event.clientY < box.top || event.clientY > box.bottom) panel.close();
                });
            }
            const focusedRow = () => fields.querySelector("[data-start]:focus");
            for (const event of ["focusin", "click"]) {
                fields.addEventListener(event, e => mark(e.target.closest("[data-start]"), true));
            }
            // Scrolling a focused row into view can fire pointerover under a stationary pointer.
            fields.addEventListener("pointermove", e => mark(e.target.closest("[data-start]") || focusedRow()));
            fields.addEventListener("pointerleave", () => mark(focusedRow()));
            fields.addEventListener("focusout", () => mark());
            document.addEventListener("focusin", showTip);
            // Opening a dialog or scrolling can fire pointerover under a stationary pointer.
            document.addEventListener("pointermove", showTip);
            document.addEventListener("focusout", hideTip);
            document.addEventListener("pointerout", event => {
                if (tipTarget?.contains(event.target)) hideTip();
            });
            document.addEventListener("scroll", () => {
                if (tipTarget && !tip.hidden && tipFromFocus && Date.now() - tipShownAt < 200 && document.activeElement === tipTarget) {
                    positionTip(tipTarget);
                    return;
                }
                hideTip();
            }, true);
            document.addEventListener("keydown", event => {
                if (event.key === "Escape" && tipTarget && !tip.hidden && !event.target?.closest?.("dialog[open]")) {
                    event.preventDefault();
                    event.stopImmediatePropagation();
                    hideTip();
                }
            }, true);
        }
        return {
            node, button, dialog, display, renderReview, comparison, remember, showHistory, settings,
            showPreview, chooseExport, download, init,
            formatFieldLabel, formatDiffValue, formatOperationLabel, copyButton, renderTechnicalDetails, resolveDiffTooltipKey,
            showTopAlert, clearTopAlert, undoLast,
            hasHistory: () => histories.size > 0,
            forgetHistory: key => histories.delete(key),
            clearHistory() {
                histories.clear();
                byId("history-drawer-list").replaceChildren();
            },
            collapsed: () => preferences.collapse,
        };
    };
})();
