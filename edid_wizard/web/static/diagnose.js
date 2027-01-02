/* Read-only bottleneck diagnostic modal for active or offline EDIDs. */
(() => {
    "use strict";

    const api = window.EDIDWIZ = window.EDIDWIZ || {};
    const DIALOG_ID = "diagnose-dialog";
    const TITLE_ID = "diagnose-title";
    const MIN_DIM = 1;
    const MAX_DIM = 16384;
    const MIN_HZ = 1;
    const MAX_HZ = 1000;
    const VALID_BPCS = new Set([8, 10, 12]);
    const SEVERITIES = new Set(["danger", "warning", "info"]);
    const SEVERITY_LABELS = {
        danger: "Critical",
        warning: "Warning",
        info: "Info",
    };

    let dialogEl = null;
    let elements = null;
    let requestSeq = 0;
    let activeController = null;
    let activeRequestEdidHex = "";
    let activeRequestConnector = "";
    let lastEdidHex = "";
    let returnFocusEl = null;
    let restoreFocusOnClose = true;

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

    function cancelInFlight() {
        requestSeq++;
        if (activeController) {
            const controller = activeController;
            activeController = null;
            activeRequestEdidHex = "";
            activeRequestConnector = "";
            try {
                controller.abort();
            } catch (_) {
                // Ignore abort errors from non-standard environments.
            }
        }
    }

    function restoreReturnFocus() {
        const target = returnFocusEl;
        const shouldRestore = restoreFocusOnClose;
        returnFocusEl = null;
        restoreFocusOnClose = true;
        if (!shouldRestore || !target || !target.isConnected) return;
        const ownerMenu = typeof target.closest === "function" ? target.closest("details") : null;
        const focusTarget = (ownerMenu && !ownerMenu.open) ? ownerMenu.querySelector("summary") : target;
        if (focusTarget && focusTarget.isConnected && !focusTarget.disabled) {
            focusTarget.focus?.({preventScroll: true});
        }
    }

    function closeDialog(opts = {}) {
        if (!dialogEl) return;
        if (opts && opts.restoreFocus === false) {
            restoreFocusOnClose = false;
        }
        const hadInFlight = Boolean(activeController);
        cancelInFlight();
        if (typeof dialogEl.close === "function" && dialogEl.open) {
            if (hadInFlight && elements) setStatus("");
            dialogEl.close();
        } else {
            dialogEl.removeAttribute("open");
            if (elements) {
                elements.runBtn.disabled = false;
                if (hadInFlight) setStatus("");
            }
            restoreReturnFocus();
        }
    }

    function openModalElement(dialog) {
        if (dialog.open) return;
        if (typeof dialog.showModal === "function") {
            dialog.showModal();
        } else {
            dialog.setAttribute("open", "");
        }
    }

    function formatHz(value) {
        const num = Number(value);
        if (!Number.isFinite(num) || num <= 0) return "";
        return (Math.round(num * 100) / 100) + " Hz";
    }

    function formatClockMhz(khz) {
        const num = Number(khz);
        if (!Number.isFinite(num) || num <= 0) return "\u2014";
        return (Math.round((num / 1000) * 100) / 100) + " MHz";
    }

    function formatBool(value, trueText = "Yes", falseText = "No") {
        if (value === true) return trueText;
        if (value === false) return falseText;
        return "Not reported";
    }

    function setAlert(message) {
        if (!elements) return;
        const text = typeof message === "string" ? message.trim() : "";
        elements.alert.textContent = text;
        elements.alert.hidden = !text;
    }

    function setStatus(message) {
        if (!elements) return;
        const text = typeof message === "string" ? message.trim() : "";
        elements.status.textContent = text;
        elements.status.hidden = !text;
    }

    function clearResults() {
        if (!elements) return;
        elements.results.replaceChildren();
    }

    function addDefRow(list, term, value) {
        if (value === undefined || value === null || value === "") return;
        list.append(node("dt", term), node("dd", String(value)));
    }

    function formatCount(value, fallback) {
        if (value === null || value === undefined || value === "" || typeof value === "boolean") {
            return fallback;
        }
        const num = Number(value);
        return Number.isFinite(num) ? String(num) : fallback;
    }

    function isDebugfsLimited(report) {
        if (report?.active_signal?.debugfs_access_limited === true) return true;
        if (report?.link_summary?.debugfs_access_limited === true) return true;
        return Array.isArray(report?.findings)
            && report.findings.some(item => item && item.code === "debugfs_access_limited");
    }

    function buildCompletionStatus(report) {
        if (typeof report?.summary === "string" && report.summary.trim()) {
            return report.summary.trim();
        }
        const findings = Array.isArray(report?.findings) ? report.findings.length : 0;
        if (findings > 0) {
            return "Display analysis complete (" + findings + (findings === 1 ? " finding)." : " findings).");
        }
        return "Display analysis complete.";
    }

    function renderSummarySection(report) {
        const section = node("section", null, "diagnose-summary review-section");
        const headingText = typeof report.summary === "string" && report.summary.trim()
            ? report.summary.trim()
            : "Display analysis complete.";
        section.append(node("p", headingText, "diagnose-summary-text"));

        const counts = node("div", null, "diagnose-mode-counts");
        const edidCount = formatCount(report.edid_mode_count, "\u2014");
        const kernelCount = formatCount(report.kernel_mode_count, "Not reported");
        const hasResolutionOnlyKernel = Array.isArray(report.findings)
            && report.findings.some(item => item && item.code === "kernel_modes_resolution_only");
        const kernelLabel = hasResolutionOnlyKernel ? "Kernel resolutions: " : "Kernel modes: ";
        const allPruned = report.kernel_mode_count != null
            && Number(report.kernel_mode_count) === 0
            && report.edid_mode_count != null
            && Number(report.edid_mode_count) > 0;
        counts.append(
            node("span", "EDID modes: " + edidCount, "status-badge diagnose-count-badge"),
            node(
                "span",
                kernelLabel + kernelCount,
                allPruned
                    ? "status-badge badge-error diagnose-count-badge"
                    : "status-badge diagnose-count-badge"
            )
        );
        section.append(counts);

        const target = report.target && typeof report.target === "object" ? report.target : null;
        if (target && target.width && target.height) {
            const hzText = formatHz(target.refresh_hz);
            const parts = [
                (target.explicit ? "Target: " : "Highest EDID mode: ") +
                target.width + "\u00d7" + target.height + (hzText ? " @ " + hzText : ""),
            ];
            if (target.bpc != null) parts.push(target.bpc + " bpc");
            if (target.timing_method) parts.push(String(target.timing_method));
            if (Number(target.pixel_clock_mhz) > 0) parts.push(target.pixel_clock_mhz + " MHz");
            if (Number(target.required_rgb_gbps) > 0) parts.push("~" + target.required_rgb_gbps + " Gbit/s RGB");
            section.append(node("p", parts.join(" \u00b7 "), "guided-hint diagnose-target-note"));
        }

        if (isDebugfsLimited(report)) {
            const ws = window.EDIDWIZ.workspace;
            const snap = ws?.snapshot?.();
            const snapConnector = typeof snap?.origin?.connector === "string"
                ? snap.origin.connector.trim()
                : "";
            const reportConnector = typeof report.connector === "string"
                ? report.connector.trim()
                : "";
            const connector = reportConnector || snapConnector;
            const liveBound = Boolean(
                snapConnector
                && (typeof ws?.isBound === "function" ? ws.isBound() : true)
            );
            const cliName = (typeof ws?.adminCli === "function" && ws.adminCli()) || "edid-wizard";
            const cliCmd = "sudo " + cliName + " diagnose" + (connector ? " " + connector : "");
            const note = node("p", null, "guided-hint diagnose-telemetry-note");
            note.append(
                "Hardware link telemetry (wire bit depth, pixel format, DSC, link rate, and DisplayPort lanes) " +
                "was not checked because Linux debugfs access is restricted. "
            );
            if (liveBound) {
                note.append(
                    "Use ",
                    node("strong", "Read hardware link details"),
                    " in the live signal strip and re-run Diagnose, or run ",
                    node("code", cliCmd),
                    " in a terminal."
                );
            } else {
                note.append(
                    "Run ",
                    node("code", cliCmd),
                    " in a terminal to include hardware link details."
                );
            }
            section.append(note);
        }

        return section;
    }

    function renderFindingsSection(findingsList) {
        const section = node("section", null, "diagnose-section diagnose-findings");
        section.append(node("h3", "Findings"));
        const list = Array.isArray(findingsList) ? findingsList : [];
        if (!list.length) {
            section.append(node("p", "No findings reported.", "guided-hint"));
            return section;
        }
        const stack = node("div", null, "diagnose-findings-list");
        for (const item of list) {
            if (!item || typeof item !== "object") continue;
            const rawSev = typeof item.severity === "string" ? item.severity.toLowerCase() : "info";
            const severity = SEVERITIES.has(rawSev) ? rawSev : "info";
            const card = node(
                "article",
                null,
                "diagnose-finding diagnose-finding-" + severity + " signal-change-item signal-change-" + severity
            );
            if (typeof item.code === "string" && item.code.trim()) {
                card.dataset.findingCode = item.code.trim();
            }
            const head = node("div", null, "diagnose-finding-head");
            const badgeClass = severity === "danger"
                ? "status-badge badge-error"
                : severity === "warning"
                    ? "status-badge badge-warn"
                    : "status-badge";
            head.append(
                node("span", SEVERITY_LABELS[severity], badgeClass),
                node("strong", item.title || "Observation", "diagnose-finding-title")
            );
            card.append(head);
            if (item.detail) {
                card.append(node("p", item.detail, "diagnose-finding-detail"));
            }
            stack.append(card);
        }
        section.append(stack);
        return section;
    }

    function renderRecommendationsSection(recsList) {
        const section = node("section", null, "diagnose-section diagnose-recommendations");
        section.append(node("h3", "Recommended quick fixes"));
        const list = Array.isArray(recsList) ? recsList : [];
        if (!list.length) {
            section.append(node("p", "No quick-fix changes suggested.", "guided-hint"));
            return section;
        }
        const doc = window.EDIDWIZ.workspace?.snapshot?.()?.data?.document || null;
        const isExpert = Boolean(document.body?.classList?.contains("expert-mode"));
        const launchLabel = isExpert ? "Open guided task" : "Open in Quick fix";
        const container = node("ul", null, "diagnose-rec-list");
        for (const rec of list) {
            if (!rec || typeof rec !== "object") continue;
            const item = node("li", null, "diagnose-rec-item review-section");
            const head = node("div", null, "diagnose-rec-head");
            head.append(node("strong", rec.title || "Suggested fix", "diagnose-rec-title"));
            if (rec.experimental === true) {
                head.append(
                    " ",
                    node("span", "Experimental", "status-badge badge-warn diagnose-experimental-badge")
                );
            }
            item.append(head);
            if (rec.summary) {
                item.append(node("p", rec.summary, "diagnose-rec-summary guided-hint"));
            }
            const actions = node("div", null, "diagnose-rec-actions");
            const eligibilityReason = rec.wizard_id && doc && typeof window.WIZARD_ELIGIBILITY === "function"
                ? (window.WIZARD_ELIGIBILITY(rec.wizard_id, doc) || "")
                : "";
            const launchBtn = button(launchLabel, () => {
                closeDialog({restoreFocus: false});
                window.EDIDWIZ.launchWizard?.(rec.wizard_id, rec.prefill);
            }, "mod-btn mod-btn-primary mod-btn-small diagnose-rec-btn");
            if (!rec.wizard_id || eligibilityReason) {
                launchBtn.disabled = true;
                if (eligibilityReason) launchBtn.title = eligibilityReason;
            }
            actions.append(launchBtn);
            if (eligibilityReason) {
                actions.append(node("span", eligibilityReason, "guided-hint"));
            }
            item.append(actions);
            container.append(item);
        }
        section.append(container);
        return section;
    }

    function renderLinkAndAudioSection(report) {
        const section = node("section", null, "diagnose-section diagnose-link-section");
        section.append(node("h3", "Link, DisplayPort & audio summary"));
        const link = report.link_summary && typeof report.link_summary === "object"
            ? report.link_summary
            : {};
        const audio = report.audio_overhead && typeof report.audio_overhead === "object"
            ? report.audio_overhead
            : {};
        const debugfsLimited = isDebugfsLimited(report);
        const missingActiveText = debugfsLimited
            ? "Not checked (restricted debugfs)"
            : "Not reported";
        const dl = node("dl", null, "guided-facts diagnose-link-summary");

        addDefRow(dl, "Active link rate", link.active_link_rate || missingActiveText);
        addDefRow(
            dl,
            "Active bit depth",
            link.active_bpc !== null && link.active_bpc !== undefined
                ? link.active_bpc + " bpc"
                : missingActiveText
        );
        addDefRow(dl, "Active pixel format", link.active_pixel_format || missingActiveText);
        addDefRow(
            dl,
            "Active DSC",
            link.active_dsc === true || link.active_dsc === false
                ? formatBool(link.active_dsc, "Active", "Off")
                : missingActiveText
        );

        const frlRate = Number(link.max_frl_rate || 0);
        const frlText = frlRate > 0
            ? "FRL" + frlRate + (Number(link.max_frl_gbps) > 0 ? " (" + link.max_frl_gbps + " Gbit/s)" : "")
            : (link.has_hdmi_vsdb || link.has_hf_vsdb ? "Not advertised (TMDS only)" : "None");
        addDefRow(dl, "HDMI FRL cap", frlText);

        const maxTmds = Number(link.max_tmds_mhz || 0);
        let tmdsText = maxTmds > 0 ? maxTmds + " MHz" : "Not reported";
        if (maxTmds > 0 && Number(link.legacy_tmds_mhz) > 0 && Number(link.forum_tmds_mhz) > 0 &&
            Number(link.legacy_tmds_mhz) !== Number(link.forum_tmds_mhz)) {
            tmdsText += " (VSDB " + link.legacy_tmds_mhz + " / HF " + link.forum_tmds_mhz + ")";
        }
        addDefRow(dl, "HDMI TMDS cap", tmdsText);

        if (link.dsc_1p2 || link.has_hf_vsdb) {
            const dscBits = [link.dsc_1p2 ? "Supported" : "Off"];
            if (link.dsc_1p2 && Number(link.dsc_frl_rate) > 0) {
                dscBits.push("FRL" + link.dsc_frl_rate + (Number(link.dsc_frl_gbps) > 0 ? " (" + link.dsc_frl_gbps + " Gbit/s)" : ""));
            }
            if (link.dsc_1p2 && Number(link.dsc_max_slices) > 0) {
                dscBits.push(link.dsc_max_slices + " slices");
            }
            addDefRow(dl, "HDMI DSC 1.2", dscBits.join(" \u00b7 "));
        }

        if (link.vrr_min_hz != null || link.vrr_max_hz != null) {
            const vrrMax = link.vrr_max_hz ? link.vrr_max_hz + " Hz" : "active mode";
            addDefRow(dl, "HDMI VRR", (link.vrr_min_hz ?? "0") + "\u2013" + vrrMax);
        }
        if (link.range_max_v_hz || link.range_max_clock_mhz) {
            const rangeBits = [];
            if (link.range_min_v_hz != null && link.range_max_v_hz != null) {
                rangeBits.push(link.range_min_v_hz + "\u2013" + link.range_max_v_hz + " Hz");
            } else if (link.range_max_v_hz != null) {
                rangeBits.push("up to " + link.range_max_v_hz + " Hz");
            }
            if (link.range_max_h_khz != null) rangeBits.push("max " + link.range_max_h_khz + " kHz");
            if (link.range_max_clock_mhz != null) rangeBits.push("max " + link.range_max_clock_mhz + " MHz");
            addDefRow(dl, "Base range limits", rangeBits.join(" \u00b7 "));
        }

        if (link.dp_lanes !== null && link.dp_lanes !== undefined) {
            addDefRow(dl, "DP lanes", String(link.dp_lanes));
        }
        if (link.dp_rate) {
            addDefRow(dl, "DP rate", String(link.dp_rate));
        }
        if (link.dp_fec_capable !== null && link.dp_fec_capable !== undefined) {
            addDefRow(dl, "DP FEC", formatBool(link.dp_fec_capable, "Capable", "Not supported"));
        }
        if (link.dp_dsc_capable !== null && link.dp_dsc_capable !== undefined) {
            addDefRow(dl, "DP DSC", formatBool(link.dp_dsc_capable, "Capable", "Not supported"));
        }
        if (link.dp_mst !== null && link.dp_mst !== undefined) {
            addDefRow(dl, "DP MST", formatBool(link.dp_mst, "Active", "Off"));
        }

        let audioText = typeof audio.summary === "string" && audio.summary.trim()
            ? audio.summary.trim()
            : "Not reported";
        if (audio.has_audio === true && !audio.summary) {
            const bits = [];
            if (Number(audio.max_sample_rate_hz) > 0) bits.push((Number(audio.max_sample_rate_hz) / 1000) + " kHz");
            if (audio.packets_per_sample != null) bits.push(audio.packets_per_sample + " pkt/sample");
            if (Number(audio.max_channels) > 0) bits.push(audio.max_channels + " ch");
            if (Number(audio.sad_count) > 0) bits.push(audio.sad_count + " SAD(s)");
            audioText = bits.length ? bits.join(" \u00b7 ") : "Audio declared";
        }
        addDefRow(dl, "Audio blanking", audioText);

        section.append(dl);
        return section;
    }

    function renderPrunedModesSection(report) {
        const list = Array.isArray(report.pruned_modes) ? report.pruned_modes : [];
        const details = node("details", null, "technical-details diagnose-pruned");
        details.append(node("summary", "Pruned modes (" + list.length + ")"));

        if (!list.length) {
            const text = report.kernel_mode_count == null
                ? "Kernel mode list was not available for this source, so pruned modes could not be compared."
                : "No EDID modes are missing from the kernel mode list.";
            details.append(node("p", text, "guided-hint"));
            return details;
        }

        const tableWrap = node("div", null, "diagnose-pruned-wrap");
        const table = node("table", null, "diff-table diagnose-pruned-table");
        const thead = table.createTHead();
        const headRow = thead.insertRow();
        for (const label of ["Mode", "Source", "Clock", "Reason"]) {
            const th = node("th", label);
            th.scope = "col";
            headRow.append(th);
        }
        const tbody = table.createTBody();
        for (const mode of list) {
            if (!mode || typeof mode !== "object") continue;
            const row = tbody.insertRow();
            const fallbackLabel = mode.width && mode.height
                ? mode.width + "\u00d7" + mode.height + (mode.refresh_hz ? " @ " + formatHz(mode.refresh_hz) : "")
                : "\u2014";
            row.append(
                node("td", mode.label || fallbackLabel),
                node("td", mode.source || "\u2014"),
                node("td", formatClockMhz(mode.pixel_clock_khz)),
                node("td", mode.reason_text || mode.reason_code || "\u2014")
            );
        }
        tableWrap.append(table);
        details.append(tableWrap);
        return details;
    }

    function renderReport(report) {
        if (!elements) return;
        const fragment = document.createDocumentFragment();
        fragment.append(
            renderSummarySection(report),
            renderFindingsSection(report.findings),
            renderRecommendationsSection(report.recommendations),
            renderLinkAndAudioSection(report),
            renderPrunedModesSection(report)
        );
        elements.results.replaceChildren(fragment);

        const target = report.target && typeof report.target === "object" ? report.target : null;
        if (target && !elements.width.value && !elements.height.value && !elements.hz.value) {
            if (target.width) elements.width.placeholder = String(target.width);
            if (target.height) elements.height.placeholder = String(target.height);
            if (target.refresh_hz) elements.hz.placeholder = String(target.refresh_hz);
        }
    }

    function readTargetInputs() {
        const wBad = Boolean(elements.width.validity?.badInput);
        const hBad = Boolean(elements.height.validity?.badInput);
        const hzBad = Boolean(elements.hz.validity?.badInput);
        if (wBad || hBad) {
            return {error: "Target width and height must be whole numbers from 1 through 16384."};
        }
        if (hzBad) {
            return {error: "Target refresh rate must be a number from 1 through 1000 Hz."};
        }

        const wRaw = elements.width.value.trim();
        const hRaw = elements.height.value.trim();
        const hzRaw = elements.hz.value.trim();

        let width = null;
        let height = null;
        let hz = null;
        if (wRaw !== "") {
            width = Number(wRaw);
            if (!Number.isInteger(width) || width < MIN_DIM || width > MAX_DIM) {
                return {error: "Target width and height must be whole numbers from 1 through 16384."};
            }
        }
        if (hRaw !== "") {
            height = Number(hRaw);
            if (!Number.isInteger(height) || height < MIN_DIM || height > MAX_DIM) {
                return {error: "Target width and height must be whole numbers from 1 through 16384."};
            }
        }
        if (hzRaw !== "") {
            hz = Number(hzRaw);
            if (!Number.isFinite(hz) || hz < MIN_HZ || hz > MAX_HZ) {
                return {error: "Target refresh rate must be a number from 1 through 1000 Hz."};
            }
        }

        const anyTarget = Boolean(wRaw || hRaw || hzRaw);
        const allTarget = Boolean(wRaw && hRaw && hzRaw);
        if (anyTarget && !allTarget) {
            return {error: "Enter target width, height, and refresh rate together, or leave all three blank."};
        }

        const bpc = Number(elements.bpc.value);
        const payload = {
            target_bpc: VALID_BPCS.has(bpc) ? bpc : 8,
        };
        if (allTarget) {
            payload.target_width = width;
            payload.target_height = height;
            payload.target_hz = hz;
        }
        return {payload};
    }

    async function runDiagnose() {
        if (!elements) return;
        const snap = window.EDIDWIZ.workspace?.snapshot?.();
        if (!snap || !snap.data?.edid_hex) {
            cancelInFlight();
            elements.form.hidden = true;
            elements.empty.hidden = false;
            elements.runBtn.disabled = false;
            setStatus("");
            setAlert("");
            clearResults();
            return;
        }

        elements.empty.hidden = true;
        elements.form.hidden = false;

        const parsed = readTargetInputs();
        if (parsed.error) {
            cancelInFlight();
            elements.runBtn.disabled = false;
            setStatus("");
            clearResults();
            setAlert(parsed.error);
            return;
        }

        const requestFn = window.EDIDWIZ.workspace?.request;
        if (typeof requestFn !== "function") {
            cancelInFlight();
            elements.runBtn.disabled = false;
            setStatus("");
            clearResults();
            setAlert("Diagnostic analysis is unavailable right now.");
            return;
        }

        const payload = {
            edid_hex: snap.data.edid_hex,
            ...parsed.payload,
        };
        if (typeof snap.origin?.connector === "string" && snap.origin.connector.trim()) {
            payload.connector = snap.origin.connector.trim();
        }

        cancelInFlight();
        const seq = requestSeq;
        const controller = typeof AbortController === "function" ? new AbortController() : null;
        activeController = controller;
        activeRequestEdidHex = snap.data.edid_hex;
        activeRequestConnector = payload.connector || "";
        setAlert("");
        clearResults();
        setStatus("Analyzing display capabilities and link limits\u2026");
        elements.runBtn.disabled = true;

        try {
            const requestOptions = {
                method: "POST",
                body: JSON.stringify(payload),
            };
            if (controller) requestOptions.signal = controller.signal;
            const report = await requestFn("/api/diagnose", requestOptions);
            if (seq !== requestSeq) return;
            if (!report || typeof report !== "object") {
                setStatus("");
                setAlert("The server returned an incomplete diagnostic report.");
                return;
            }
            renderReport(report);
            setStatus(buildCompletionStatus(report));
        } catch (error) {
            if (seq !== requestSeq || error?.name === "AbortError" || controller?.signal?.aborted) {
                if (seq === requestSeq) setStatus("");
                return;
            }
            setStatus("");
            clearResults();
            setAlert(error?.message || "Could not analyze this display right now.");
        } finally {
            if (activeController === controller) {
                activeController = null;
                activeRequestEdidHex = "";
                activeRequestConnector = "";
            }
            if (seq === requestSeq && elements) {
                elements.runBtn.disabled = false;
            }
        }
    }

    function makeField(id, labelText, control) {
        const wrap = node("div", null, "diagnose-field");
        const label = node("label", labelText);
        label.htmlFor = id;
        control.id = id;
        wrap.append(label, control);
        return wrap;
    }

    function ensureDialog() {
        const existing = document.getElementById(DIALOG_ID);
        if (existing && elements && dialogEl === existing) return dialogEl;

        if (existing && !elements) existing.remove();

        const dialog = node("dialog", null, "modal-dialog workspace-dialog diagnose-dialog");
        dialog.id = DIALOG_ID;
        dialog.setAttribute("aria-labelledby", TITLE_ID);

        const header = node("div", null, "modal-header");
        const title = node("h2", "Diagnose limits", "modal-title");
        title.id = TITLE_ID;
        const closeIcon = button("\u00d7", () => closeDialog(), "modal-close");
        closeIcon.setAttribute("aria-label", "Close diagnose limits");
        closeIcon.autofocus = true;
        header.append(title, closeIcon);

        const body = node("div", null, "modal-body diagnose-body");

        const empty = node(
            "p",
            "Read a display or open an EDID file first, then run Diagnose limits to inspect bottlenecks and pruned modes.",
            "diagnose-empty guided-hint"
        );
        empty.hidden = true;

        const form = node("form", null, "diagnose-form");
        form.noValidate = true;
        const controls = node("div", null, "diagnose-controls wiz-grid");

        const widthInput = node("input");
        widthInput.type = "number";
        widthInput.min = String(MIN_DIM);
        widthInput.max = String(MAX_DIM);
        widthInput.step = "1";
        widthInput.inputMode = "numeric";
        widthInput.placeholder = "Auto";

        const heightInput = node("input");
        heightInput.type = "number";
        heightInput.min = String(MIN_DIM);
        heightInput.max = String(MAX_DIM);
        heightInput.step = "1";
        heightInput.inputMode = "numeric";
        heightInput.placeholder = "Auto";

        const hzInput = node("input");
        hzInput.type = "number";
        hzInput.min = String(MIN_HZ);
        hzInput.max = String(MAX_HZ);
        hzInput.step = "any";
        hzInput.inputMode = "decimal";
        hzInput.placeholder = "Auto";

        const bpcSelect = node("select");
        for (const depth of [8, 10, 12]) {
            const option = node("option", depth + " bpc");
            option.value = String(depth);
            bpcSelect.append(option);
        }
        bpcSelect.value = "8";

        const runBtn = node("button", "Analyze", "mod-btn mod-btn-primary diagnose-run-btn");
        runBtn.type = "submit";
        runBtn.id = "diagnose-run-btn";

        const actionWrap = node("div", null, "diagnose-field diagnose-run-wrap");
        actionWrap.append(runBtn);

        controls.append(
            makeField("diagnose-width", "Width (px)", widthInput),
            makeField("diagnose-height", "Height (px)", heightInput),
            makeField("diagnose-hz", "Refresh (Hz)", hzInput),
            makeField("diagnose-bpc", "Color depth", bpcSelect),
            actionWrap
        );
        form.append(controls);
        form.addEventListener("submit", event => {
            event.preventDefault();
            runDiagnose();
        });

        const alertEl = node("div", "", "diagnose-alert workspace-warning");
        alertEl.setAttribute("role", "alert");
        alertEl.hidden = true;

        const statusEl = node("p", "", "diagnose-status guided-hint");
        statusEl.setAttribute("role", "status");
        statusEl.setAttribute("aria-live", "polite");
        statusEl.hidden = true;

        const resultsEl = node("div", null, "diagnose-results");

        body.append(empty, form, alertEl, statusEl, resultsEl);

        const footer = node("div", null, "modal-footer");
        footer.append(button("Close", () => closeDialog(), "mod-btn mod-btn-secondary"));

        dialog.append(header, body, footer);
        dialog.addEventListener("close", () => {
            const hadInFlight = Boolean(activeController);
            cancelInFlight();
            if (elements) {
                elements.runBtn.disabled = false;
                if (hadInFlight) setStatus("");
            }
            restoreReturnFocus();
        });
        dialog.addEventListener("click", event => {
            if (event.target !== dialog || !dialog.open) return;
            const box = dialog.getBoundingClientRect();
            if (event.clientX < box.left || event.clientX > box.right ||
                event.clientY < box.top || event.clientY > box.bottom) {
                closeDialog();
            }
        });

        document.body.append(dialog);
        dialogEl = dialog;
        elements = {
            empty,
            form,
            width: widthInput,
            height: heightInput,
            hz: hzInput,
            bpc: bpcSelect,
            runBtn,
            alert: alertEl,
            status: statusEl,
            results: resultsEl,
            closeIcon,
        };
        return dialog;
    }

    function applyOpenOptions(opts, edidHex) {
        if (!elements) return;
        const options = opts && typeof opts === "object" ? opts : {};
        const switchedDoc = edidHex !== lastEdidHex;
        const hasOptTarget = options.width !== undefined || options.height !== undefined || options.hz !== undefined;
        const curFilled = [elements.width.value.trim(), elements.height.value.trim(), elements.hz.value.trim()].filter(Boolean).length;
        const curBad = Boolean(
            elements.width.validity?.badInput
            || elements.height.validity?.badInput
            || elements.hz.validity?.badInput
        );
        if (switchedDoc || (!hasOptTarget && (curBad || (curFilled > 0 && curFilled < 3)))) {
            elements.width.value = "";
            elements.height.value = "";
            elements.hz.value = "";
            elements.width.placeholder = "Auto";
            elements.height.placeholder = "Auto";
            elements.hz.placeholder = "Auto";
            if (switchedDoc) elements.bpc.value = "8";
            lastEdidHex = edidHex;
        }
        if (options.width !== undefined && options.width !== null && options.width !== "") {
            elements.width.value = String(options.width);
        }
        if (options.height !== undefined && options.height !== null && options.height !== "") {
            elements.height.value = String(options.height);
        }
        if (options.hz !== undefined && options.hz !== null && options.hz !== "") {
            elements.hz.value = String(options.hz);
        }
        if (options.bpc !== undefined && options.bpc !== null && VALID_BPCS.has(Number(options.bpc))) {
            elements.bpc.value = String(Number(options.bpc));
        }
    }

    function onWorkspaceChange() {
        if (!activeController) return;
        const snap = window.EDIDWIZ.workspace?.snapshot?.();
        const currentHex = snap?.data?.edid_hex || "";
        const currentConnector = typeof snap?.origin?.connector === "string"
            ? snap.origin.connector.trim()
            : "";
        if (currentHex !== activeRequestEdidHex || currentConnector !== activeRequestConnector) {
            cancelInFlight();
            setStatus("");
            if (elements) elements.runBtn.disabled = false;
        }
    }

    function open(opts = {}) {
        const dialog = ensureDialog();
        if (!dialog.open) {
            const candidate = typeof Element !== "undefined" && opts?.returnFocus instanceof Element
                ? opts.returnFocus
                : document.activeElement;
            returnFocusEl = candidate
                && candidate !== document.body
                && candidate !== document.documentElement
                && !dialog.contains(candidate)
                ? candidate
                : null;
            restoreFocusOnClose = true;
        }
        const snap = window.EDIDWIZ.workspace?.snapshot?.();
        cancelInFlight();
        setAlert("");
        setStatus("");
        clearResults();

        if (!snap || !snap.data?.edid_hex) {
            lastEdidHex = "";
            elements.form.hidden = true;
            elements.empty.hidden = false;
            elements.runBtn.disabled = false;
            openModalElement(dialog);
            elements.closeIcon.focus?.({preventScroll: true});
            return Promise.resolve();
        }

        applyOpenOptions(opts, snap.data.edid_hex);
        elements.empty.hidden = true;
        elements.form.hidden = false;
        openModalElement(dialog);
        elements.closeIcon.focus?.({preventScroll: true});
        return runDiagnose();
    }

    if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
        document.addEventListener("edid-workspace-change", onWorkspaceChange);
    }

    api.diagnose = Object.freeze({open});
})();
