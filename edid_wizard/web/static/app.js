/* One active editor. Switching sources keeps reviewed copies in this tab. */
(() => {
    "use strict";
    if (new URLSearchParams(location.hash.substring(1)).has("token")) {
        history.replaceState(history.state, "", location.pathname + location.search);
    }

    const api = window.EDIDWIZ ||= {};
    const $ = id => document.getElementById(id);
    const selector = $("connector-select");
    const status = $("status-text");
    const warning = $("warning-text");
    const tickets = new WeakSet();
    const modeKey = "edid-wizard-mode";
    let original = null;
    let current = null;
    let previousFile = null;
    let key = null;
    let sourceName = "";
    let preparingBatch = false;
    let revision = 0;
    let marksVersion = 0;
    let bound = false;
    let loading = false;
    let candidateTrialActive = false;
    let rebindBackup = null;
    let connectors = [];
    let connectorStatuses = new Map();
    let identities = new Map();
    let connectorLoadError = "";
    let userSelectedConnector = false;
    let startupIdentifyDone = false;
    let capabilities = null;
    let capabilitiesPromise = null;
    let listing = 0;
    let reviewOpen = false;
    let catalogPromise;
    const polkitCancelledMessage = "Authentication was cancelled. No changes were made.";

    function adminCli() {
        return (typeof capabilities?.admin_cli === "string" && capabilities.admin_cli.trim()) ||
            document.querySelector('meta[name="admin-cli"]')?.content || "edid-wizard";
    }

    function polkitReasonText(reason, detail = "") {
        const cli = adminCli();
        const code = typeof reason === "string" ? reason.trim() : "";
        let text;
        switch (code) {
            case "pkexec_missing":
                text = "Desktop authentication (Polkit) cannot run because pkexec is not installed on this system. Install polkit/pkexec or use the terminal command below.";
                break;
            case "pkexec_not_setuid":
                text = "Desktop authentication (Polkit) cannot run because pkexec is missing its setuid permission. Check your polkit package or use the terminal command below.";
                break;
            case "policy_missing":
                text = `Desktop authentication (Polkit) policy is missing for this installation. Run sudo ${cli} install-polkit --dry-run to review setup, or use the terminal command below.`;
                break;
            case "policy_mismatch":
                text = `Desktop authentication (Polkit) policy does not match this installation. Run sudo ${cli} install-polkit --dry-run to review repairing it, or use the terminal command below.`;
                break;
            case "policy_untrusted":
                text = `Desktop authentication (Polkit) policy failed root-ownership or permission checks. Run sudo ${cli} install-polkit --dry-run to inspect it, or reinstall EDID Wizard.`;
                break;
            case "helpers_missing":
                text = `Desktop authentication (Polkit) helper programs are missing. Run sudo ${cli} install-polkit --dry-run to review installing them, or reinstall EDID Wizard.`;
                break;
            case "helpers_in_system_prefix":
                text = `Desktop authentication (Polkit) helpers are installed in the system prefix rather than this installation's prefix. Use the system-installed EDID Wizard or run sudo ${cli} install-polkit --dry-run to review.`;
                break;
            case "helpers_untrusted":
                text = `Desktop authentication (Polkit) helper programs failed root-ownership or permission checks. Reinstall EDID Wizard or run sudo ${cli} install-polkit --dry-run.`;
                break;
            case "helpers_unreadable":
                text = `Desktop authentication (Polkit) helper programs could not be read. Check file permissions or run sudo ${cli} install-polkit --dry-run.`;
                break;
            case "helpers_not_executable":
                text = `Desktop authentication (Polkit) helper programs are not executable. Run sudo ${cli} install-polkit --dry-run or reinstall EDID Wizard.`;
                break;
            case "invalid_paths":
                text = "Desktop authentication (Polkit) could not resolve trusted helper paths for this installation. Reinstall EDID Wizard or use the terminal command below.";
                break;
            case "unsupported_platform":
                text = "Desktop authentication (Polkit) is not supported on this platform. Use the terminal command below.";
                break;
            case "already_root":
                text = "EDID Wizard is already running as root; desktop authentication is not required.";
                break;
            default:
                text = code
                    ? `Desktop authentication (Polkit) is unavailable (${code}). Run sudo ${cli} install-polkit --dry-run to inspect setup, or use the terminal command below.`
                    : `Desktop authentication (Polkit) is not configured for this installation. Run sudo ${cli} install-polkit --dry-run to inspect setup, or use the terminal command below.`;
        }
        const extra = typeof detail === "string" ? detail.trim() : "";
        if (extra && !text.includes(extra)) text += " " + extra;
        return text;
    }

    function needsSudoCommands(context = {}) {
        const cli = adminCli();
        const conn = context?.connector || selector.value || "<connector>";
        const commands = [];
        let exportNote = "";
        const action = context?.action || "";
        if (context?.command) commands.push(String(context.command));
        switch (action) {
            case "write":
                commands.push(`sudo ${cli} write ${conn} edid-modified.bin --dry-run`);
                if (context?.allowExport !== false) {
                    exportNote = "Export a reviewed file first, or run the preview command with sudo in a terminal (edid-modified.bin):";
                }
                break;
            case "write-group": {
                const list = Array.isArray(context?.connectors) && context.connectors.length
                    ? context.connectors.map(name => `${name} <file.bin>`).join(" ")
                    : "<connector> <file.bin> ...";
                commands.push(`sudo ${cli} write-group ${list} --dry-run`);
                if (context?.allowExport !== false) {
                    exportNote = "Export each reviewed binary file first, then preview the group trial in a terminal:";
                }
                break;
            }
            case "restore":
                if (!commands.length) {
                    commands.push(context?.backup_path
                        ? `sudo ${cli} restore-override ${context.backup_path} --dry-run`
                        : `sudo ${cli} persist-status ${conn}`);
                }
                break;
            case "bypass":
                if (!commands.length) commands.push(`sudo ${cli} clear-override ${conn} --rescan --dry-run`);
                break;
            case "persist": {
                const method = context?.method || "auto";
                if (!commands.length) {
                    commands.push(`sudo ${cli} persist ${conn} edid-modified.bin --method ${method} --dry-run`);
                }
                if (context?.allowExport !== false) {
                    exportNote = "Export a reviewed binary file first (edid-modified.bin), then preview installation in a terminal:";
                }
                break;
            }
            case "persist-group":
                if (!commands.length) commands.push(`sudo ${cli} persist-group --dry-run`);
                if (context?.allowExport !== false) {
                    exportNote = "Export each reviewed binary file first, then preview the group installation in a terminal:";
                }
                break;
            case "confirm":
                if (!commands.length && context?.installation_id) {
                    commands.push(`sudo ${cli} confirm ${conn} --installation-id ${context.installation_id} --confirm`);
                }
                break;
            case "unpersist":
                if (!commands.length && context?.installation_id) {
                    commands.push(`sudo ${cli} unpersist ${conn} --installation-id ${context.installation_id} --dry-run`);
                }
                break;
            case "unpersist-group":
                if (!commands.length) {
                    const pairs = Array.isArray(context?.installations) && context.installations.length
                        ? context.installations.map(row => `--installation ${row.connector} ${row.installation_id}`).join(" ")
                        : "<connector> <installation-id> ...";
                    commands.push(`sudo ${cli} unpersist-group ${pairs} --dry-run`);
                }
                break;
            case "reset-all":
                if (!commands.length) commands.push(`sudo ${cli} reset-all --dry-run`);
                break;
            case "retry-service-reload":
                if (!commands.length && context?.recovery_id) {
                    commands.push(`sudo ${cli} retry-service-reload ${conn} --recovery-id ${context.recovery_id} --dry-run`);
                }
                break;
            case "signal":
                if (!commands.length) commands.push(`sudo ${cli} signal ${conn}`);
                break;
            case "override-status":
                if (!commands.length) commands.push(`sudo ${cli} override-status ${conn}`);
                break;
            default:
                if (!commands.length) {
                    commands.push(`sudo ${cli} install-polkit --dry-run`);
                    commands.push(conn && conn !== "<connector>"
                        ? `sudo ${cli} persist-status ${conn}`
                        : `sudo ${cli} persist-status`);
                }
                break;
        }
        return {commands: [...new Set(commands)], exportNote};
    }

    function needsSudoContent(error, context = {}, options = {}) {
        const detail = error?.data || {};
        const reason = detail.polkit_reason ?? capabilities?.polkit_reason ?? "";
        const polkitDetail = detail.polkit_detail ?? capabilities?.polkit_detail ?? "";
        const open = options.open ?? (capabilities?.polkit_available !== true);
        const box = ui.node("div", null, "guided-install-review");
        box.append(ui.node("p", "Administrator access is needed. " + polkitReasonText(reason, polkitDetail)));
        const {commands, exportNote} = needsSudoCommands(context);
        if (exportNote) box.append(ui.node("p", exportNote));
        else if (!commands.length) box.append(ui.node("p", "Export a reviewed file first, or run the preview command with sudo in a terminal."));
        if (commands.length) {
            const details = ui.node("details", null, "guided-command");
            details.open = Boolean(open);
            details.append(ui.node("summary", "Terminal command"));
            for (const cmd of commands) {
                const row = ui.node("div", null, "technical-detail-row");
                row.append(ui.node("code", cmd), makeCopyButton(cmd, "Copy command"));
                details.append(row);
            }
            box.append(details);
        }
        return box;
    }

    function makeCopyButton(text, label = "Copy") {
        if (typeof ui.copyButton === "function") return ui.copyButton(text, label);
        return ui.button(label, () => {
            navigator.clipboard?.writeText(String(text))
                .then(() => notify("Copied to clipboard.", "info", {preserveAlert: true}))
                .catch(() => notify("Could not copy automatically.", "warning", {preserveAlert: true}));
        }, "mod-btn mod-btn-secondary mod-btn-compact");
    }

    function renderTechnicalBlock(entries, {open = capabilities?.polkit_available !== true, summary = "Technical details & checksums"} = {}) {
        const clean = (entries || []).filter(item => item && item.value != null && String(item.value).trim() !== "");
        if (!clean.length) return null;
        if (typeof ui.renderTechnicalDetails === "function") {
            return ui.renderTechnicalDetails(clean.map(item => [String(item.label), String(item.value), true]), {open, summary});
        }
        const details = ui.node("details", null, "technical-details");
        details.open = Boolean(open);
        details.append(ui.node("summary", summary));
        for (const item of clean) {
            const row = ui.node("div", null, "technical-detail-row");
            const text = String(item.value);
            row.append(ui.node("strong", String(item.label) + " "), ui.node("code", text, "workspace-digest"));
            row.append(makeCopyButton(text, item.copyLabel || ("Copy " + item.label)));
            details.append(row);
        }
        return details;
    }

    function closeHeaderMenus(except = null) {
        for (const id of ["header-file-menu", "header-more-menu"]) {
            const menu = $(id);
            if (menu && menu !== except && menu.open) menu.open = false;
        }
    }

    function loadCapabilities() {
        capabilitiesPromise ??= request("/api/capabilities").then(data => {
            if (data && typeof data === "object") {
                capabilities = freeze(data);
                announce("edid-capabilities-change");
            } else {
                capabilitiesPromise = null;
            }
            return capabilities;
        }).catch(() => {
            capabilitiesPromise = null;
            return null;
        });
        return capabilitiesPromise;
    }

    function freeze(data) {
        if (data && typeof data === "object" && !Object.isFrozen(data)) {
            for (const value of Object.values(data)) freeze(value);
            Object.freeze(data);
        }
        return data;
    }

    function announce(name) {
        document.dispatchEvent(new CustomEvent(name));
    }

    function notify(message, level = "info", {preserveAlert = false} = {}) {
        const keepAlert = preserveAlert && warning.textContent;
        const important = !keepAlert && (level === "error" || level === "warning");
        status.textContent = important ? "" : String(message);
        status.title = status.textContent;
        if (!keepAlert) {
            warning.textContent = important ? String(message) : "";
            warning.title = warning.textContent;
        }
    }

    function failure(message, data, code) {
        const reason = new Error(message);
        reason.data = data;
        reason.status = code;
        return reason;
    }

    function stale() {
        const error = new Error("The source or edits changed. Review the current document again.");
        error.name = "StaleReview";
        return error;
    }

    function formatAppliedBeforeError(error) {
        const detail = error?.data ?? error;
        if (detail?.committed !== false || !Array.isArray(detail.applied_before_error) || !detail.applied_before_error.length) {
            return "";
        }
        const labels = detail.applied_before_error
            .map(name => {
                const raw = typeof name === "string" ? name.trim() : "";
                if (!raw) return "";
                return (typeof ui.formatOperationLabel === "function" ? ui.formatOperationLabel(raw) : "") ||
                    raw.replaceAll("_", " ");
            })
            .filter(Boolean);
        return labels.length ? `Earlier steps discarded: ${labels.join(", ")}.` : "";
    }

    function reportError(error, context = {}) {
        if (error?.name === "StaleReview") {
            notify("An earlier request was cancelled because the display or edits changed. Review again if needed.", "warning");
            return;
        }
        const detail = error?.data;
        if (detail?.code === "polkit_cancelled") {
            notify(polkitCancelledMessage);
            return;
        }
        const message = error?.message || "This operation could not be completed.";
        const metaParts = [];
        if (typeof detail?.stage === "string" && detail.stage.trim()) metaParts.push("Stage: " + detail.stage.trim());
        if (detail?.exit_code != null && detail.exit_code !== "") metaParts.push("Exit code: " + String(detail.exit_code));
        if (typeof detail?.request_id === "string" && detail.request_id.trim()) metaParts.push("Request ID: " + detail.request_id.trim());
        const hintText = typeof detail?.hint === "string" && detail.hint.trim() ? detail.hint.trim() : "";
        const fallbackParts = [message];
        if (hintText && !message.includes(hintText)) fallbackParts.push(hintText);
        if (detail?.needs_sudo) {
            fallbackParts.push("Administrator access is needed, and desktop authentication (Polkit) is not configured for this installation. Export a reviewed file first, or run the preview command with sudo in a terminal.");
        } else if (detail?.rollback_failed) {
            fallbackParts.push("Check the reported display state before attempting another change.");
        }
        if (detail?.backup_path) fallbackParts.push(`Recovery backup: ${detail.backup_path}`);
        if (metaParts.length) fallbackParts.push(metaParts.join(" · "));
        const fullAlert = fallbackParts.join("\n");
        const hasOpenDialog = Boolean(document.querySelector("#modal-root[open]"));
        if (hasOpenDialog) {
            notify(fullAlert, "error");
            if (typeof ui.showTopAlert === "function") ui.showTopAlert(fullAlert, "error");
            return;
        }
        notify(message, "error");
        if (detail?.committed === false && Array.isArray(detail.applied_before_error)) {
            const discarded = formatAppliedBeforeError(error);
            const text = [discarded ? `${message}\n${discarded}` : message,
                hintText, metaParts.join(" · ")].filter(Boolean).join("\n");
            ui.dialog({title: "Review failed", message: text, error: true}).catch(() => {
                notify(fullAlert, "error");
                if (typeof ui.showTopAlert === "function") ui.showTopAlert(fullAlert, "error");
            });
            return;
        }
        const hasErrors = Array.isArray(detail?.errors) && detail.errors.some(item => String(item ?? "").trim());
        const hasDiagnostics = Boolean(hintText || metaParts.length || (typeof detail?.reason === "string" && detail.reason.trim()));
        if (!detail?.needs_sudo && !detail?.rollback_failed && !detail?.backup_path && !hasErrors && !hasDiagnostics) return;
        const content = ui.node("div", null, "guided-install-review");
        if (hintText && !message.includes(hintText)) {
            content.append(ui.node("p", hintText));
        }
        if (detail.needs_sudo) {
            content.append(needsSudoContent(error, context));
        } else if (detail.rollback_failed) {
            content.append(ui.node("p", "Check the reported display state before attempting another change.", "workspace-warning"));
        }
        if (detail.rolled_back === true) {
            content.append(ui.node("p", "Rollback reported that previous settings were restored. Verify status before retrying."));
        } else if (detail.rolled_back === false) {
            content.append(ui.node("p", "Rollback was not confirmed. Check status before making further changes.", "workspace-warning"));
        } else if (Array.isArray(detail.rolled_back) && detail.rolled_back.length) {
            content.append(ui.node("p", "Rolled back: " + detail.rolled_back.map(item => String(item)).join(", ")));
        }
        if (hasErrors) {
            content.append(ui.node("h3", "Reported errors"));
            const list = ui.node("ul", null, "guided-paths");
            for (const item of detail.errors) {
                const text = String(item ?? "").trim();
                if (text) list.append(ui.node("li", text));
            }
            content.append(list);
        }
        if (detail.backup_path) {
            content.append(ui.node("p", `Recovery backup: ${detail.backup_path}`, "workspace-command"));
        }
        const techEntries = [
            detail?.stage ? {label: "Stage", value: detail.stage} : null,
            detail?.reason ? {label: "Reason code", value: detail.reason} : null,
            detail?.exit_code != null && detail.exit_code !== "" ? {label: "Exit code", value: detail.exit_code} : null,
            detail?.request_id ? {label: "Request ID", value: detail.request_id} : null,
        ];
        const techBlock = renderTechnicalBlock(techEntries, {
            open: capabilities?.polkit_available !== true,
            summary: "Technical details",
        });
        if (techBlock) content.append(techBlock);
        const title = detail.rollback_failed ? "Recovery needs attention" :
            detail.needs_sudo ? "Administrator access required" : "Operation failed";
        ui.dialog({title, message, content, error: true}).catch(() => {
            notify(fullAlert, "error");
            if (typeof ui.showTopAlert === "function") ui.showTopAlert(fullAlert, "error");
        });
    }

    function run(fn, context = {}) {
        Promise.resolve().then(fn).catch(error => reportError(error, context));
    }

    async function exchange(path, options = {}, binary = false) {
        const {_csrfRetried = false, ...fetchOptions} = options;
        const url = new URL(path, location.origin);
        if (url.origin !== location.origin || !url.pathname.startsWith("/api/") || url.username || url.password ||
            url.hash || url.searchParams.has("token")) throw new Error("Invalid local API path.");
        const method = (fetchOptions.method || "GET").toUpperCase();
        if (!["GET", "POST"].includes(method)) throw new Error("Unsupported request method.");
        const headers = new Headers(fetchOptions.headers);
        if (method === "POST") {
            const csrf = document.querySelector('meta[name="csrf-token"]')?.content;
            if (!csrf) throw new Error(
                "The EDID Wizard session is incomplete. Reload this page; if that fails, open More → Stop server in any open EDID Wizard tab before re-launching."
            );
            headers.set("X-CSRF-Token", csrf);
            if (fetchOptions.body instanceof FormData) headers.delete("Content-Type");
            else if (fetchOptions.body != null) headers.set("Content-Type", "application/json");
        }
        let response;
        try {
            response = await fetch(url, {...fetchOptions, method, headers, redirect: "error",
                credentials: "same-origin", mode: "same-origin", cache: "no-store", referrerPolicy: "same-origin"});
        } catch (error) {
            if (error?.name === "AbortError") throw error;
            throw failure(
                "The EDID Wizard server did not respond (it may have stopped). Check the current state before trying again. To restart, open More → Stop server in any open EDID Wizard tab if still reachable, then re-launch EDID Wizard.",
                null, 0
            );
        } finally {
            window.__edidRecorder?.request(method, url.pathname, response?.status || 0);
        }
        const type = response.headers.get("Content-Type") || "";
        if (binary && response.ok) {
            if (!type.startsWith("application/octet-stream")) throw new Error("Unexpected export response.");
            return response.blob();
        }
        let data;
        if (type.includes("application/json")) {
            try { data = await response.json(); } catch (_) { /* Handle an incomplete response below. */ }
        }
        if (response.status === 403 && !_csrfRetried && !api.signal?.isStopped?.() &&
            (data?.code === "csrf_token_invalid" || data?.reason === "csrf_token_invalid")) {
            try {
                const tokenResp = await fetch(new URL("/api/csrf-token", location.origin), {
                    method: "GET", redirect: "error", credentials: "same-origin",
                    mode: "same-origin", cache: "no-store", referrerPolicy: "same-origin",
                });
                const tokenData = tokenResp.ok ? await tokenResp.json() : null;
                if (!api.signal?.isStopped?.() &&
                    typeof tokenData?.csrf_token === "string" && tokenData.csrf_token.length > 0) {
                    const meta = document.querySelector('meta[name="csrf-token"]');
                    if (meta) meta.setAttribute("content", tokenData.csrf_token);
                    return exchange(path, {...fetchOptions, _csrfRetried: true}, binary);
                }
            } catch (_) { /* Fall through to the original 403 error. */ }
        }
        if (!response.ok || !data || typeof data !== "object") {
            const fallback = response.status === 401
                ? "EDID Wizard session expired. Open More → Stop server in any existing EDID Wizard tab before re-launching from your application menu (a new launch starts a fresh session without this tab's drafts or trial history), or open the current launch link from your terminal."
                : response.status === 403
                    ? "EDID Wizard denied access. Check your browser's local origin/privacy settings and file permissions; reload this tab to refresh your security token."
                    : "EDID Wizard returned an incomplete response. Check the current state before trying again.";
            const message = typeof data?.error === "string" ? data.error : fallback;
            throw failure(message, data, response.status);
        }
        return data;
    }

    const request = (path, options = {}) => exchange(path, options);
    const post = (path, value) => request(path, {method: "POST", body: JSON.stringify(value)});

    function catalog() {
        catalogPromise ??= request("/api/catalog").then(freeze).catch(error => {
            catalogPromise = null;
            throw error;
        });
        return catalogPromise;
    }

    function snapshot() {
        if (loading || !current) return null;
        return Object.freeze({key, original_hex: original.edid_hex, origin: original.origin, data: current, revision});
    }

    function fresh(reference) {
        if (!reference || !current || loading || reference.revision !== revision) throw stale();
    }

    function reviewPost(reference, path, value) {
        // A failed review belongs to the same source and revision as a successful one.
        const response = value instanceof FormData ? request(path, {method: "POST", body: value}) : post(path, value);
        return response.finally(() => fresh(reference));
    }

    function checked(data, connector, source = null) {
        if (!data?.document?.base || !data.review || !data.parsed?.base || !data.review_token ||
            !Array.isArray(data.document.extensions) || data.document.extensions.length + 1 !== data.size_bytes / 128 ||
            data.document.extensions.some((ext, i) => ext?.index !== i + 1) ||
            !data.origin?.token || data.origin.connector !== connector ||
            data.origin.model_profile !== (source ? source.origin.model_profile : data.model_profile ? true : undefined) ||
            !/^(?:[0-9a-f]{256})+$/.test(data.edid_hex) || data.edid_hex.length !== data.size_bytes * 2 ||
            data.review.sha256 !== data.document.sha256 ||
            data.origin.original_sha256 !== data.review.original_sha256 ||
            (source ? data.origin.token !== source.origin.token || !data.diff :
                data.document.sha256 !== data.origin.original_sha256)) {
            throw new Error("The server response does not match the requested EDID. Read the source again.");
        }
        if (!source) data.blockOrigins = data.document.extensions.map(ext => ext.tag === 240 ? null : ext.index);
        return freeze(data);
    }

    const propertyFields = [["range", 253, "limits"], ["name", 252, "name"], ["serial", 255, "text_serial"]];

    // Excluded property values belong to a single reviewed copy in this tab.
    // Keep them out of EDID bytes, device writes and unrelated edit requests.
    function excludedProperties(input, data, operations = []) {
        const saved = {};
        const base = data.document.base;
        const change = operations.findLast(op => ["set_property_inclusion", "copy_resolutions"].includes(op.type));
        const edit = data.property_inclusion ?? (change?.type === "set_property_inclusion" ? change.params : null);
        const before = input.document?.base;
        const range = before?.display_range_limits;
        const requested = input.pastedChoices;
        for (const [key, tag, field] of propertyFields) {
            if (base.descriptors.some(d => d.tag === tag)) continue;
            const previous = input.excludedProperties?.[key];
            if (!change) {
                if (previous) saved[key] = previous;
                continue;
            }
            // Omitted CRU properties stay in this tab. Copy the five requested limits,
            // but only the inclusion choices for the recipient's own name and serial.
            if (key === "range" && requested?.range) {
                const value = requested.range;
                if (value[4] % 10 || (base.edid_revision < 4 && value.slice(0, 4).some(rate => rate > 255)))
                    throw new Error("The omitted limits cannot be copied exactly. Check the target revision and use a 10 MHz clock step.");
                saved.range = {value, include: true, template: null};
                continue;
            }
            // A paste changes the inclusion flags, never the recipient's identity.
            // An uploaded plan may also leave the value implicit in the input EDID.
            let value = edit?.[field];
            if (data.property_inclusion) value ??= previous?.value;
            if (value == null && (!edit || requested)) {
                value = previous?.value ?? (key === "range" ? range && [
                    range.min_v_rate_hz, range.max_v_rate_hz, range.min_h_rate_khz, range.max_h_rate_khz,
                    range.max_pixel_clock_mhz,
                ] : input.document.property_text[field]);
            }
            if (!value) continue;
            const item = {value, include: edit?.include.includes(key) ?? Boolean(requested?.[key])};
            if (key === "range") {
                const row = before?.descriptors.find(d => d.tag === tag);
                item.template = edit?.range_template || row?.raw || previous?.template || null;
            }
            saved[key] = item;
        }
        return saved;
    }

    function checkedEdit(response, source, input, operations = []) {
        const data = checked(response, source.origin.connector, source);
        // A move refers to the request's input slots. A reset of the entire extension
        // list can instead restart the chain at the authenticated original.
        const {block_origins: positions, block_origins_from_original: reset = false} = data;
        const previous = reset ? source.blockOrigins : input.blockOrigins;
        const extensions = data.document.extensions;
        const seen = new Set();
        if (typeof reset !== "boolean" || !Array.isArray(positions) || positions.length !== extensions.length) {
            throw new Error("The editor did not identify the source of each extension block.");
        }
        const blockOrigins = positions.map((position, i) => {
            if (position === null) return null;
            if (!Number.isInteger(position) || position < 1 || position > previous.length ||
                extensions[i].tag === 240 || seen.has(position)) {
                throw new Error("The editor returned an invalid extension block position.");
            }
            seen.add(position);
            return previous[position - 1];
        });
        return freeze({...data, blockOrigins, excludedProperties: excludedProperties(input, data, operations)});
    }

    function sameProperties(a, b) {
        return JSON.stringify(a.excludedProperties || {}) === JSON.stringify(b.excludedProperties || {});
    }

    function sameCopy(a, b) {
        // Equal EDID bytes can still have different reset targets or excluded values.
        return a.edid_hex === b.edid_hex && sameProperties(a, b) &&
            a.blockOrigins.every((index, i) => index === b.blockOrigins[i]);
    }

    const hasPending = () => false;

    function hasEdits() {
        return !!current && !sameCopy(current, original);
    }

    function isBound() {
        return Boolean(current && bound && !loading && original?.origin?.connector &&
            selector.value === original.origin.connector);
    }

    function readyReason() {
        if (!current) return "no_source";
        if (loading) return "loading";
        if (!original?.origin?.connector) return "offline";
        if (api.statusBar?.isMarked(original.origin.connector)) return "marked_for_removal";
        if (trials.isUnknown?.()) return "trial_unknown";
        if (trials.isActive?.()) return "trial_active";
        if (trials.isActing?.()) return "trial_action";
        if (selector.value !== original.origin.connector) return "different_connector_selected";
        if (!bound) return "invalidated";
        return "";
    }

    function readyForDevice() {
        return readyReason() === "" && !trials.busy();
    }

    function updateControls() {
        const busy = sessionBusy();
        const actionBusy = preparingBatch || trials.busy() || api.recovery?.busy();
        const edited = hasEdits();
        selector.disabled = actionBusy || !connectors.length;
        const readBtn = $("read-btn");
        if (readBtn) readBtn.disabled = actionBusy || !selector.value;
        const refreshBtn = $("refresh-btn");
        if (refreshBtn) refreshBtn.disabled = busy;
        $("display-sources-btn").disabled = busy || (!selector.value && !connectors.length);
        const fileBtn = $("file-label");
        if (fileBtn) fileBtn.disabled = fileBlocked();
        const recoverFileBtn = $("recover-file-btn");
        if (recoverFileBtn) recoverFileBtn.disabled = busy;
        const wizardsBtn = $("wizards-btn");
        if (wizardsBtn) {
            wizardsBtn.disabled = busy || !current;
            wizardsBtn.title = !current ? "Read a display or open a file first" :
                busy ? "Finish the current action first." : "Open guided edits";
        }
        const moreDiagnoseBtn = $("more-diagnose-btn");
        if (moreDiagnoseBtn) {
            moreDiagnoseBtn.disabled = !current || loading;
            moreDiagnoseBtn.title = !current ? "Read a display or open a file first." :
                loading ? "Wait for the current read to finish." :
                    "Inspect display limits, bottlenecks, and pruned modes.";
        }
        const previewBtn = $("mod-preview-btn");
        if (previewBtn) {
            previewBtn.disabled = busy || !current || !edited;
            previewBtn.title = !current ? "Read a display or open a file first." :
                busy ? "Finish the current action first." :
                !edited ? "No changes to review yet." :
                    "Compare changes with the loaded EDID";
        }
        const modActions = $("mod-actions");
        if (modActions) modActions.hidden = !current;
        $("history-btn").disabled = busy || !current;
        const exportBtn = $("mod-export-btn");
        if (exportBtn) {
            exportBtn.disabled = !current || busy;
            exportBtn.title = !current ? "Open a display or file to export." :
                busy ? "Finish the current action first." :
                    "Review and save a file without writing to the display.";
        }
        const draftButton = $("drafts-btn");
        const marked = api.statusBar?.marked().length || 0;
        const ownerCount = api.statusBar?.owners?.().length || 0;
        draftButton.textContent = "Saved copies (" + drafts.size + ")" + (marked ? " · " + marked + " marked" : "");
        draftButton.disabled = !(drafts.size || marked) || loading || preparingBatch || Boolean(api.recovery?.busy?.());
        const multiBtn = $("multi-display-btn");
        if (multiBtn) {
            const multiEnabled = !busy && (drafts.size >= 1 || ownerCount >= 1 || marked >= 1);
            multiBtn.disabled = !multiEnabled;
            multiBtn.title = busy
                ? "Finish the current action first."
                : multiEnabled
                    ? "Review saved copies, multi-display trials, or marked removals."
                    : "Save a display copy or check installations first.";
        }
        const stopServerBtn = $("stop-server-btn");
        if (stopServerBtn && !api.signal?.isStopped?.()) {
            stopServerBtn.disabled = busy;
        }
        const cancel = $("cancel-all-btn");
        cancel.textContent = "Clear all tab work";
        cancel.title = "Clear all edits, saved copies, history, copied items, and removal marks from this tab";
        cancel.hidden = !(marked || drafts.size || ui.hasHistory() || api.hasOrganizerCopies?.());
        cancel.disabled = cancel.hidden || busy;
        const dirtyEl = $("workspace-dirty");
        if (dirtyEl) dirtyEl.hidden = true;
        const saveOrigBtn = $("save-original-btn");
        saveOrigBtn.hidden = !current || loading;
        saveOrigBtn.disabled = busy;
        const reviewFileBtn = $("review-file-btn");
        reviewFileBtn.hidden = !readyForDevice();
        reviewFileBtn.disabled = busy;
        const rReason = readyReason();
        const conn = original?.origin?.connector || "";
        const sourceText = !current ? "" : !conn ? "Offline file · " + sourceName :
            rReason === "" ? conn :
            rReason === "marked_for_removal" ? `${conn} · marked for removal` :
            rReason === "trial_active" ? `${conn} · trial active` :
            rReason === "trial_unknown" ? (!bound ? `${conn} · offline · recheck trials` : `${conn} · recheck trials`) :
            rReason === "trial_action" ? `${conn} · trial busy` :
            rReason === "loading" ? `${conn} · reading…` :
            rReason === "different_connector_selected" ? `${conn} · switch back to ${conn} or re-read` :
            `${conn} · re-read to test`;
        const sourceEl = $("workspace-source");
        sourceEl.textContent = sourceText;
        sourceEl.title = sourceText;
        const resetBtn = $("mod-reset-btn");
        if (resetBtn) {
            resetBtn.disabled = !edited || busy;
            resetBtn.title = busy
                ? "Finish the current action first."
                : edited
                    ? "Discard edits and restore the original in this browser."
                    : "No edits to reset.";
        }
        const trialBlock = trials.isUnknown?.() ? "Trial status could not be checked. Use Recheck trials in the bottom bar." :
            trials.isActive?.() ? "A display trial is active. Open Display trial active in the bottom bar." :
            trials.isActing?.() ? "Wait for the current display trial action to finish." :
            trials.busy() ? "Wait for the current display trial action to finish." : "";
        const bindingBlock = !current ? "" :
            rReason === "marked_for_removal" ? "Undo the removal mark in Saved copies before testing or installing." :
            trialBlock ? trialBlock :
            rReason === "offline" ? "Open a connected display to test or install." :
            rReason === "different_connector_selected" ? `Switch back to ${conn} or re-read before testing or installing.` :
            rReason === "invalidated" ? `Re-read ${conn} before testing or installing.` :
            rReason === "loading" ? "Wait for the current read to finish." :
            !current.review.changed ? "Make a change before starting a trial or installing." : "";
        const isExperimental = Boolean(
            current?.review?.can_experimental_activate &&
            !current?.review?.can_activate &&
            !current?.review?.replacement_id
        );
        const canTest = Boolean(current?.review?.can_activate || isExperimental);
        const writeReason = bindingBlock || (current && !canTest ? (current.review.activation_errors || []).join(" ") : "");
        const writeBtn = $("mod-write-btn");
        if (writeBtn) {
            writeBtn.disabled = !current || !!writeReason || busy;
            writeBtn.title = writeReason || (isExperimental
                ? "Test these experimental settings temporarily on the connected display (confirmation required)."
                : "Test this EDID temporarily on the connected display.");
        }
        const writeReasonEl = $("mod-write-reason");
        if (writeReasonEl) {
            writeReasonEl.textContent = writeReason;
            writeReasonEl.hidden = !writeReason;
        }
        const persistBtn = $("mod-persist-btn");
        if (persistBtn) {
            if (bindingBlock) {
                persistBtn.title = bindingBlock;
            } else if (current && !persistBtn.disabled) {
                persistBtn.title = "Check how this connector can load an override on Linux.";
            } else if (current && !persistBtn.title) {
                persistBtn.title = "Check how this connector can load an override on Linux.";
            }
        }
        const actionsReason = $("mod-actions-reason");
        if (actionsReason) {
            const compact = !current ? "" :
                rReason === "marked_for_removal" ? "Marked for removal" :
                rReason === "trial_unknown" ? "Recheck trials first" :
                rReason === "trial_active" ? "Trial active" :
                rReason === "trial_action" || trials.busy() ? "Trial busy" :
                rReason === "loading" ? "Reading…" :
                rReason === "offline" ? "Offline file · export only" :
                rReason === "different_connector_selected" ? `Switch back to ${conn} or re-read` :
                rReason === "invalidated" ? `Re-read ${conn} to test` :
                !current.review.changed ? "No changes yet" :
                !current.review.can_activate && current.review.replacement_id ? "Use Install to replace override" :
                isExperimental ? "Experimental — confirm in trial" :
                !current.review.can_activate ? "Direct test blocked" :
                persistBtn?.disabled && persistBtn.title ? persistBtn.title : "";
            actionsReason.textContent = compact;
            actionsReason.hidden = !compact;
        }
    }

    function refresh() {
        const state = snapshot();
        const profile = $("model-profile-source");
        profile.hidden = !original?.profileNote;
        profile.textContent = original?.profileNote || "";
        const save = $("save-original-btn");
        save.textContent = original?.origin.model_profile ? "Save candidate" : "Save original";
        save.title = original?.origin.model_profile ?
            "Save the profile candidate without any browser edits" : "Save the original EDID without any edits";
        const placeholder = $("mod-placeholder");
        if (placeholder) {
            if (!Object.hasOwn(placeholder.dataset, "defaultText")) {
                placeholder.dataset.defaultText = placeholder.textContent;
            }
            placeholder.hidden = Boolean(current);
            if (!current) {
                placeholder.textContent = loading ? "Reading EDID…" : placeholder.dataset.defaultText;
            }
        }
        ui.display(state, loading);
        if (current) drafts.capture(key, sourceName, original, current);
        updateControls();
        announce("edid-workspace-change");
    }

    function edited() {
        if (!current || loading) return;
        revision++;
        updateControls();
        announce("edid-workspace-input");
    }

    function invalidate() {
        bound = false;
        revision++;
        if (loading) return cancelLoad();
        updateControls();
        announce("edid-workspace-change");
    }

    function selected() {
        if (loading || original?.origin?.connector) {
            invalidate();
            notify("The selected connector changed. Read it before applying an override.", "warning");
        } else {
            updateControls();
            announce("edid-workspace-change");
        }
    }

    function selectConnector(name, {user = true} = {}) {
        if (name && !connectors.includes(name)) throw new Error("Select an available connector.");
        if (user) userSelectedConnector = true;
        if (selector.value === name) return;
        selector.value = name || "";
        selected();
    }

    const validConnectorStatus = value =>
        ["connected", "disconnected", "unknown", "unreadable"].includes(value);

    const validErrorKind = value =>
        ["disconnected", "empty", "permission_denied", "parse_error", "unreadable"].includes(value);

    function statusSortRank(status, errorKind = "") {
        if (status === "connected" && !errorKind) return 0;
        if (errorKind === "disconnected" || status === "disconnected") return 3;
        if (errorKind && ["empty", "permission_denied", "parse_error", "unreadable"].includes(errorKind)) return 1;
        if (status === "connected" || status === "unreadable") return 1;
        if (status === "unknown") return 2;
        return 2;
    }

    function errorKindLabel(name, rawStatus, errorKind) {
        if (errorKind === "disconnected" || rawStatus === "disconnected") return `${name} · disconnected`;
        if (errorKind === "empty") return rawStatus === "connected"
            ? `${name} · connected · no EDID reported` : `${name} · no EDID reported`;
        if (errorKind === "permission_denied") return `${name} · permission denied`;
        if (errorKind === "parse_error") return `${name} · EDID parse error`;
        if (errorKind === "unreadable" || rawStatus === "unreadable") return `${name} · EDID unreadable`;
        if (rawStatus === "connected") return `${name} · connected · EDID unavailable`;
        if (rawStatus === "unknown") return `${name} · status unknown · EDID unavailable`;
        return `${name} · EDID unavailable`;
    }

    function identifiedDisplays(result) {
        const labels = new Map();
        const invalid = new Error("The display inventory is incomplete. Identify the displays again.");
        const valid = api.statusBar?.validConnector || (name => typeof name === "string" && name.length > 0);
        if (!Array.isArray(result.connected_displays) || !result.read_errors ||
            typeof result.read_errors !== "object" || Array.isArray(result.read_errors)) throw invalid;
        const statusesObj = result.statuses && typeof result.statuses === "object" && !Array.isArray(result.statuses)
            ? result.statuses : null;
        const errStatusesObj = result.read_error_statuses && typeof result.read_error_statuses === "object" &&
            !Array.isArray(result.read_error_statuses) ? result.read_error_statuses : null;
        const errKindsObj = result.read_error_kinds && typeof result.read_error_kinds === "object" &&
            !Array.isArray(result.read_error_kinds) ? result.read_error_kinds : null;
        const connectorMeta = new Map();
        if (Array.isArray(result.connectors)) {
            for (const entry of result.connectors) {
                if (entry && typeof entry === "object" && valid(entry.connector)) {
                    connectorMeta.set(entry.connector, entry);
                }
            }
        }
        for (const display of result.connected_displays) {
            if (!valid(display?.connector) || labels.has(display.connector) || !validDigest(display.edid_sha256) ||
                typeof display.monitor_name !== "string" || typeof display.display_id !== "string") throw invalid;
            const st = validConnectorStatus(display.status) ? display.status : "connected";
            const label = [display.connector, display.display_id, display.monitor_name, st].filter(Boolean).join(" · ");
            labels.set(display.connector, {
                label,
                displayId: display.display_id,
                name: display.monitor_name,
                digest: display.edid_sha256,
                status: st,
                rank: 0,
                edidError: "",
                errorKind: "",
            });
        }
        // An unreadable EDID might be a permission error, an empty property or a disconnected port.
        for (const [name, entry] of Object.entries(result.read_errors)) {
            if (!valid(name) || labels.has(name)) throw invalid;
            const meta = connectorMeta.get(name);
            const entryStatus = entry && typeof entry === "object" ? entry.status : null;
            const rawStatus = validConnectorStatus(entryStatus) ? entryStatus :
                validConnectorStatus(meta?.status) ? meta.status :
                validConnectorStatus(statusesObj?.[name]) ? statusesObj[name] :
                validConnectorStatus(errStatusesObj?.[name]) ? errStatusesObj[name] :
                meta?.connected === true ? "connected" :
                meta?.connected === false ? "disconnected" : null;
            const rawKind = validErrorKind(meta?.error_kind) ? meta.error_kind :
                validErrorKind(errKindsObj?.[name]) ? errKindsObj[name] : "";
            const edidError = typeof entry === "string" ? entry :
                (entry && typeof entry === "object" && typeof (entry.edid_error || entry.error) === "string"
                    ? (entry.edid_error || entry.error) : "");
            const label = errorKindLabel(name, rawStatus, rawKind);
            const rank = statusSortRank(rawStatus || "unknown", rawKind);
            labels.set(name, {label, status: rawStatus || "unknown", rank, edidError, errorKind: rawKind});
        }
        if (labels.size !== result.connector_count) throw invalid;
        return labels;
    }

    async function refreshConnectors(identify = false) {
        const order = ++listing;
        const isStartupIdentify = identify && !startupIdentifyDone;
        if (identify) startupIdentifyDone = true;
        let result;
        try {
            result = await request(identify ? "/api/status" : "/api/connectors");
        } catch (error) {
            if (order !== listing) return connectors.slice();
            connectorLoadError = error?.message || "Could not load display connectors.";
            connectors = [];
            identities = new Map();
            connectorStatuses = new Map();
            selector.replaceChildren(new Option("Connector list unavailable", ""));
            selector.disabled = true;
            updateControls();
            announce("edid-connectors-change");
            notify(connectorLoadError, "error");
            throw error;
        }
        if (order !== listing) return connectors.slice();
        connectorLoadError = "";
        const displays = identify ? identifiedDisplays(result) : new Map();
        const names = identify ? [...displays.keys()] : result.connectors;
        if (!Array.isArray(names) || !names.every(name => typeof name === "string")) {
            connectorLoadError = "The connector inventory is unavailable.";
            selector.replaceChildren(new Option("Connector list unavailable", ""));
            selector.disabled = true;
            updateControls();
            announce("edid-connectors-change");
            throw new Error(connectorLoadError);
        }
        const statusesMap = new Map();
        if (!identify) {
            const rawStatuses = result.statuses && typeof result.statuses === "object" && !Array.isArray(result.statuses)
                ? result.statuses : null;
            if (rawStatuses) {
                for (const [name, st] of Object.entries(rawStatuses)) {
                    if (typeof name === "string" && validConnectorStatus(st)) statusesMap.set(name, st);
                }
            }
            if (Array.isArray(result.connected)) {
                for (const name of result.connected) {
                    if (typeof name === "string" && !statusesMap.has(name)) statusesMap.set(name, "connected");
                }
            }
        } else {
            for (const [name, info] of displays.entries()) {
                if (info.status) statusesMap.set(name, info.status);
            }
        }
        const hasStatusDict = !identify && result.statuses && typeof result.statuses === "object" && !Array.isArray(result.statuses);
        const hasConnectedList = !identify && Array.isArray(result.connected);
        const connectedSet = hasConnectedList
            ? new Set(result.connected.filter(name => typeof name === "string"))
            : new Set();
        const previous = selector.value;
        const prevStatus = connectorStatuses.get(previous);
        identities = displays;
        connectorStatuses = statusesMap;
        const uniqueNames = [...new Set(names)];
        if (identify) {
            connectors = uniqueNames.slice().sort((a, b) => (displays.get(a)?.rank ?? 2) - (displays.get(b)?.rank ?? 2));
        } else if (hasStatusDict) {
            connectors = uniqueNames.slice().sort((a, b) =>
                statusSortRank(statusesMap.get(a)) - statusSortRank(statusesMap.get(b)));
        } else if (hasConnectedList) {
            connectors = [...uniqueNames.filter(name => connectedSet.has(name)),
                ...uniqueNames.filter(name => !connectedSet.has(name))];
        } else {
            connectors = uniqueNames;
        }
        const options = connectors.map(name => {
            if (identify) {
                const info = displays.get(name);
                const opt = new Option(info?.label || name, name);
                if (info?.edidError) opt.title = info.edidError;
                return opt;
            }
            if (hasStatusDict && statusesMap.has(name)) {
                const st = statusesMap.get(name);
                const suffix = st === "unknown" ? "status unknown" : st;
                return new Option(`${name} · ${suffix}`, name);
            }
            const label = hasConnectedList
                ? `${name} · ${connectedSet.has(name) ? "connected" : "disconnected"}`
                : name;
            return new Option(label, name);
        });
        if (!options.length) options.push(new Option("No connectors found", ""));
        selector.replaceChildren(...options);
        const prevInfo = displays.get(previous);
        const shouldAutoSelect = identify && !original && !loading && !userSelectedConnector &&
            (!previous || (prevInfo?.status === "disconnected" || (!prevInfo && prevStatus === "disconnected"))) &&
            result.connected_displays.length > 0;
        let autoReadTarget = "";
        if (shouldAutoSelect) {
            selector.value = result.connected_displays[0].connector;
            if (selector.value !== previous) {
                notify(`Selected connected display ${selector.value}.`, "info", {preserveAlert: true});
            }
            if (isStartupIdentify && result.connected_displays.length === 1) {
                autoReadTarget = result.connected_displays[0].connector;
            }
        } else if (connectors.includes(previous)) {
            selector.value = previous;
        }
        selector.disabled = sessionBusy() || !connectors.length;
        if (previous && previous !== selector.value && (loading || original?.origin.connector)) {
            selected();
        } else if (identify && bound && original?.origin?.connector === previous) {
            const info = displays.get(previous);
            if (info?.digest && info.digest !== original.origin.original_sha256) {
                let choice = "keep";
                if (!document.querySelector("dialog[open]")) {
                    choice = await ui.dialog({
                        title: "Display EDID changed",
                        message: `The display on ${previous} reports a different EDID than the open copy. Read the new EDID? Your current edits stay in Saved copies.`,
                        actions: [
                            {label: "Keep current copy", value: "keep"},
                            {label: "Read new EDID", id: "read-new-edid-btn", value: "read"},
                        ],
                    }).catch(() => "keep");
                }
                if (order !== listing) return connectors.slice();
                if (choice === "read") {
                    updateControls();
                    announce("edid-connectors-change");
                    await loadConnector(previous).catch(err => notify(err?.message || "Could not read display.", "warning"));
                    return connectors.slice();
                }
                invalidate();
                notify(`The display on ${previous} changed. Re-read it before applying an override.`, "warning");
            } else if (!info?.digest) {
                const kind = info?.errorKind || "";
                if (kind === "disconnected") {
                    notify(`${previous} appears disconnected. Reconnect it and re-read before applying an override.`, "warning");
                } else {
                    notify(`Could not verify ${previous} right now${info?.edidError ? ": " + info.edidError : "."}`, "warning", {preserveAlert: true});
                }
            }
        }
        updateControls();
        announce("edid-connectors-change");
        if (autoReadTarget && !original && !loading && !userSelectedConnector) {
            loadConnector(autoReadTarget).catch(err => notify(err?.message || `Could not read ${autoReadTarget}.`, "warning"));
        }
        return connectors.slice();
    }

    const validDigest = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);

    async function inspectSources(requestedConnector = null) {
        const connector = requestedConnector && api.statusBar.validConnector(requestedConnector)
            ? requestedConnector
            : (api.statusBar.validConnector(selector.value) ? selector.value : (connectors[0] || ""));
        if (!api.statusBar.validConnector(connector) || loading) throw new Error("Select an available display first.");
        const order = revision;
        const inventory = listing;
        const currentSource = () => order === revision && inventory === listing && !loading;
        const [slot, saved] = await Promise.all([
            post("/api/override-status", {connector}).catch(error => ({
                error: error.message,
                status: error.status || 0,
                data: error.data || null,
            })),
            api.statusBar.statusFor(connector),
        ]);
        if (!currentSource()) return;
        if (!slot.error && (slot.connector !== connector || ![true, false, null].includes(slot.connected) ||
            ![true, false, null].includes(slot.active) || (slot.edid_sha256 !== null && !validDigest(slot.edid_sha256)) ||
            (slot.override_sha256 !== null && !validDigest(slot.override_sha256)))) {
            throw new Error("The temporary override status could not be verified.");
        }
        const content = ui.node("div", null, "workspace-review");
        if (connectors.length > 1) {
            const pickLabel = ui.node("label", "Inspect display ", "workspace-option");
            const picker = ui.node("select");
            picker.id = "inspect-sources-connector";
            for (const name of connectors) {
                const info = identities.get(name);
                picker.add(new Option(info?.label || name, name, false, name === connector));
            }
            picker.addEventListener("change", () => {
                const next = picker.value;
                if (!next || next === connector) return;
                $("modal-root")?.close();
                run(() => inspectSources(next));
            });
            pickLabel.append(picker);
            content.append(pickLabel);
        }
        const badgeRow = (...labels) => {
            const clean = labels.filter(Boolean);
            if (!clean.length) return null;
            const row = ui.node("p", null, "workspace-badges");
            for (const text of clean) row.append(ui.node("span", text, "workspace-badge"), " ");
            return row;
        };
        const item = (label, message, badges = []) => {
            content.append(ui.node("strong", label), ui.node("p", message));
            const row = badgeRow(...badges);
            if (row) content.append(row);
        };
        const live = saved.effective_hex ? (await hashEdid(saved.effective_hex)).digest : null;
        const stored = saved.persisted_hex ? await hashEdid(saved.persisted_hex).catch(() => null) : null;
        const changed = !slot.error && !saved.error && live !== slot.edid_sha256;
        const currentDigest = changed ? null : (slot.edid_sha256 || live);
        const cachedStatus = connectorStatuses.get(connector);
        const slotConnected = !slot.error ? slot.connected :
            (typeof slot.data?.connected === "boolean" ? slot.data.connected :
                typeof saved.connected === "boolean" ? saved.connected :
                live ? true :
                cachedStatus === "connected" || cachedStatus === "unreadable" ? true :
                cachedStatus === "disconnected" ? false : null);
        const state = changed ? "The display changed during the check. Check again." :
            slotConnected === false ? "Disconnected" : slotConnected === null ? "Connection unknown" :
            slot.edid_sha256 || live ? "Connected · Linux may already be using an override." :
            slotConnected ? "Connected · no readable EDID (empty or unreadable)" : "Connection unknown";
        const drmBadges = [];
        if (currentDigest && original?.origin?.connector === connector && currentDigest === original.origin.original_sha256) {
            drmBadges.push("Matches open display");
        }
        if (currentDigest && stored?.digest) {
            drmBadges.push(currentDigest === stored.digest ? "Matches installed file" : "Differs from installed file");
        }
        item("Current DRM EDID", state, drmBadges);
        const slotErrorNote = slot.error && (slot.data?.needs_sudo || slot.status === 403)
            ? `${slot.error} Read-only status checks do not trigger a Polkit prompt unless elevated.`
            : slot.error;
        const tempBadges = [];
        if (slot.override_sha256 && currentDigest) {
            tempBadges.push(slot.override_sha256 === currentDigest ? "Matches current display" : "Differs from current display");
        }
        if (slot.override_sha256 && stored?.digest) {
            tempBadges.push(slot.override_sha256 === stored.digest ? "Matches installed file" : "Differs from installed file");
        }
        item("Temporary override", slot.error ? "Unavailable. " + slotErrorNote :
            !slot.override_sha256 ? "No override in the slot." :
            changed || slot.activation_issue || slot.active === null ? "Staged · activation unverified" :
            slot.active ? "Matches the current DRM EDID. Check the picture separately." : "Staged · inactive",
            tempBadges);
        if (slot.activation_issue) content.append(ui.node("p", slot.activation_issue));
        // A drifted installation can still have a readable file. Its bytes differ from the record.
        const drift = validDigest(saved.installation_sha256) && stored?.digest !== saved.installation_sha256;
        const issues = saved.error || saved.issues?.join(" ") ||
            (drift ? "The installed EDID differs from its record or could not be read." : "");
        const pendingReboot = saved.display_state_label === "pending_reboot" ||
            (saved.pending_confirmation && !saved.trial_boot_id && !saved.udev_oneshot && !api.statusBar.verified(saved));
        item("Startup installation", issues ? "Unverified. " + issues :
            saved.transaction_pending || saved.service_reload_id ? "Recovery pending" :
            !saved.installation_id ? "No managed installation found." :
            saved.installed_method + (saved.pending_confirmation ? " · trial pending" : "") +
                (api.statusBar.verified(saved) && !changed ? " · active" :
                    pendingReboot ? " · pending next reboot (not active yet)" : " · activation unverified"));
        if (drift) item("Installation record", "Expected copy does not match the installed file.");
        if (!issues && validDigest(saved.pre_install_sha256)) {
            item("Before installation", "Open this backup offline from Installations. It may already contain an override.");
        }
        const techBlock = renderTechnicalBlock([
            currentDigest ? {label: "Current DRM EDID SHA-256", value: currentDigest, copyLabel: "Copy"} : null,
            slot.override_sha256 ? {label: "Temporary override SHA-256", value: slot.override_sha256, copyLabel: "Copy"} : null,
            stored?.digest ? {label: "Installed file SHA-256", value: stored.digest, copyLabel: "Copy"} : null,
            drift && validDigest(saved.installation_sha256) ? {label: "Recorded SHA-256", value: saved.installation_sha256, copyLabel: "Copy"} : null,
            !issues && validDigest(saved.pre_install_sha256) ? {label: "Pre-install backup SHA-256", value: saved.pre_install_sha256, copyLabel: "Copy"} : null,
        ], {open: capabilities?.polkit_available !== true, summary: "Technical details & checksums"});
        if (techBlock) content.append(techBlock);
        const cli = adminCli();
        if (!slot.error && Array.isArray(slot.retained_backups) && slot.retained_backups.length) {
            content.append(ui.node("strong", "Retained override backups"));
            for (const backup of slot.retained_backups) {
                const card = ui.node("div", null, "workspace-draft");
                const bPath = String(backup?.backup_path || "");
                const row = ui.node("p");
                row.append(ui.node("code", bPath.split("/").at(-1) || bPath), " ");
                if (backup?.matches_current_override === true) {
                    row.append(ui.node("span", "Matches current override", "workspace-badge"), " ");
                }
                if (bPath) row.append(makeCopyButton(bPath, "Copy path"));
                card.append(row);
                const previewCmd = backup?.recovery_preview_command ||
                    (bPath ? `sudo ${cli} restore-override ${bPath} --dry-run` : "");
                const bDetails = renderTechnicalBlock([
                    bPath ? {label: "Backup path", value: bPath, copyLabel: "Copy"} : null,
                    validDigest(backup?.applied_sha256) ? {label: "Applied SHA-256", value: backup.applied_sha256, copyLabel: "Copy"} : null,
                    validDigest(backup?.original_sha256) ? {label: "Original SHA-256", value: backup.original_sha256, copyLabel: "Copy"} : null,
                    previewCmd ? {label: "Preview restore", value: previewCmd, copyLabel: "Copy"} : null,
                    backup?.recovery_command ? {label: "Restore command", value: backup.recovery_command, copyLabel: "Copy"} : null,
                ], {open: capabilities?.polkit_available !== true, summary: "Backup details & restore command"});
                if (bDetails) card.append(bDetails);
                content.append(card);
            }
        }
        if (!slot.error && slot.retained_backups_access_limited) {
            content.append(ui.node("p",
                "Retained override backups are administrator-readable (0600) and could not be listed without elevation.",
                "workspace-note"));
        }
        if (slot.error && (slot.data?.needs_sudo || slot.status === 403 || slotConnected === true)) {
            const details = ui.node("details", null, "guided-command");
            details.open = capabilities?.polkit_available !== true;
            details.append(ui.node("summary", "Inspect this display in an administrator terminal"));
            const inspectCmd = `sudo ${cli} override-status ${connector}`;
            const inspectRow = ui.node("div", null, "technical-detail-row");
            inspectRow.append(ui.node("code", inspectCmd), makeCopyButton(inspectCmd, "Copy command"));
            details.append(inspectRow);
            if (slotConnected === true) {
                const reprobeCmd = `sudo ${cli} reprobe ${connector} --dry-run`;
                const reprobeRow = ui.node("div", null, "technical-detail-row");
                reprobeRow.append(ui.node("code", reprobeCmd), makeCopyButton(reprobeCmd, "Copy command"));
                details.append(reprobeRow);
            }
            details.append(ui.node("p", "These read-only/preview commands leave the display unchanged."));
            content.append(details);
        } else if (!slot.error && !changed && slot.connected) {
            const details = ui.node("details", null, "guided-command");
            details.append(ui.node("summary", "Preview a display scan or temporary override change in a terminal"));
            const preview = (command, option = "") => {
                const cmd = "sudo " + cli + " " + command + " " + connector + option + " --dry-run";
                const row = ui.node("div", null, "technical-detail-row");
                row.append(ui.node("code", cmd), makeCopyButton(cmd, "Copy command"));
                details.append(row);
            };
            if (slot.override_sha256) {
                if (slot.edid_sha256) preview("clear-override");
                preview("clear-override", " --rescan");
                details.append(ui.node("p", "A confirmed rescan bypasses this override and can blank the display. " +
                    "There is no automatic replay if the scan fails."));
            }
            if (!slot.override_sha256 || !slot.activation_issue) preview("reprobe");
            details.append(ui.node("p", "These previews leave the display unchanged. Check the recovery steps before confirming."));
            content.append(details);
        }
        const actions = [{label: "Close", value: null}];
        if (!slot.error && !changed && slot.override_sha256) {
            actions.push({label: "Open temporary copy offline", id: "open-staged-btn", value: "open"});
        }
        if (!currentSource()) return;
        const choice = await ui.dialog({title: "Display sources · " + connector, content, actions});
        if (choice !== "open" || !currentSource()) return;
        return replaceSource(async () => {
            const check = () => {
                if (!currentSource()) throw stale();
            };
            check();
            const copy = await post("/api/override-status", {connector, sha256: slot.override_sha256}).finally(check);
            if (copy.connector !== connector || copy.override_sha256 !== slot.override_sha256)
                throw new Error("The temporary override changed. Check the display sources again.");
            const bytes = await verifiedBytes(copy.override_hex, slot.override_sha256).finally(check);
            return loadFile(new File([bytes], connector + "-temporary.bin", {type: "application/octet-stream"}));
        });
    }

    function leaveSource() {
        if (key && !original?.origin.connector && !drafts.get(key)) ui.forgetHistory(key);
        key = original = current = previousFile = null;
        bound = false;
    }

    function cancelLoad() {
        revision++;
        loading = false;
        if (rebindBackup) {
            ({key, sourceName, original, current} = rebindBackup);
            rebindBackup = null;
            bound = false;
        } else if (previousFile) {
            ({original, current} = previousFile);
            previousFile = null;
        } else leaveSource();
        refresh();
    }

    async function rebindCurrent(connector) {
        if (!current || !original?.origin?.connector || original.origin.connector !== connector || loading) return false;
        if (selector.value !== connector) {
            const wasBound = bound;
            bound = false;
            updateControls();
            if (wasBound) announce("edid-workspace-change");
            return false;
        }
        const order = ++revision;
        const prevOriginal = original;
        const prevCurrent = current;
        const wasUnedited = sameCopy(prevCurrent, prevOriginal);
        rebindBackup = {key, sourceName, original: prevOriginal, current: prevCurrent};
        loading = true;
        updateControls();
        const failRebind = (message = "") => {
            rebindBackup = null;
            bound = false;
            loading = false;
            updateControls();
            announce("edid-workspace-change");
            if (message) notify(message, "warning");
            return false;
        };
        try {
            const freshOriginal = checked(await post("/api/read/" + encodeURIComponent(connector), {}), connector);
            if (order !== revision || original !== prevOriginal || current !== prevCurrent ||
                selector.value !== connector) {
                if (order === revision && selector.value !== connector) {
                    return failRebind();
                }
                return false;
            }
            if (freshOriginal.edid_hex !== prevOriginal.edid_hex) {
                return failRebind(`The EDID on ${connector} changed. Read the display again before applying changes.`);
            }
            let nextCurrent = freshOriginal;
            if (!wasUnedited) {
                const response = await post("/api/modify", {
                    original_hex: freshOriginal.edid_hex,
                    origin: freshOriginal.origin,
                    edid_hex: prevCurrent.edid_hex,
                    modifications: [],
                });
                if (order !== revision || original !== prevOriginal || current !== prevCurrent ||
                    selector.value !== connector) {
                    if (order === revision && selector.value !== connector) {
                        return failRebind();
                    }
                    return false;
                }
                nextCurrent = checkedEdit(response, freshOriginal, prevCurrent, []);
                if (nextCurrent.edid_hex !== prevCurrent.edid_hex) {
                    return failRebind(`Could not re-verify the open edits against ${connector}. Re-read the display to continue.`);
                }
            }
            if (order !== revision || original !== prevOriginal || current !== prevCurrent ||
                selector.value !== connector) {
                if (order === revision && selector.value !== connector) {
                    return failRebind();
                }
                return false;
            }
            rebindBackup = null;
            original = freshOriginal;
            current = nextCurrent;
            bound = true;
            loading = false;
            const base = freshOriginal.document.base;
            const displayId = `${base.manufacturer_id}${base.model_code.toString(16).toUpperCase().padStart(4, "0")}`;
            const monitorName = freshOriginal.document.display_name || base.monitor_name || "";
            const label = [connector, displayId, monitorName, "connected"].filter(Boolean).join(" · ");
            identities.set(connector, {
                label,
                displayId,
                name: monitorName,
                digest: freshOriginal.origin.original_sha256,
                status: "connected",
                rank: 0,
                edidError: "",
                errorKind: "",
            });
            refresh();
            notify(`Re-verified ${connector} against the current browser copy.`);
            return true;
        } catch (error) {
            if (order !== revision) return false;
            return failRebind(error?.message || `Could not re-read ${connector}. Check the connection and try again.`);
        }
    }

    async function load(connector, action, name, expected = null) {
        const identified = identities.get(connector);
        const order = ++revision;
        rebindBackup = null;
        // Overlapping reads share the last offline file until one replacement passes validation.
        loading = true;
        if (current && !original.origin.connector) {
            previousFile = {original, current};
            original = current = null;
        } else if (!previousFile) leaveSource();
        refresh();
        notify(connector ? `Reading ${connector}…` : "Reading file…");
        try {
            const data = checked(await action(), connector);
            if (revision !== order || (connector && selector.value !== connector)) throw stale();
            const newKey = drafts.identify(data);
            const saved = expected || drafts.get(newKey);
            const candidate = saved ? await drafts.restore(saved, data) : data;
            if (revision !== order || (connector && selector.value !== connector)) throw stale();
            // Identify can finish while the read or a saved draft is still being checked.
            if (connector && [identified, identities.get(connector)].some(
                label => label && label.digest !== data.origin.original_sha256
            )) throw new Error("This display changed since identification. Identify the displays again before reading.");
            if (previousFile) leaveSource();
            key = newKey;
            sourceName = name;
            original = data;
            current = candidate;
            bound = !!connector;
            if (connector) {
                const base = data.document.base;
                const displayId = `${base.manufacturer_id}${base.model_code.toString(16).toUpperCase().padStart(4, "0")}`;
                const monitorName = data.document.display_name || base.monitor_name || "";
                const label = [connector, displayId, monitorName, "connected"].filter(Boolean).join(" · ");
                identities.set(connector, {
                    label,
                    displayId,
                    name: monitorName,
                    digest: data.origin.original_sha256,
                    status: "connected",
                    rank: 0,
                    edidError: "",
                    errorKind: "",
                });
            }
            loading = false;
            refresh();
            notify(saved ? `Verified ${connector} and resumed its draft. Reset restores the original.` :
                `Loaded ${data.size_bytes} bytes${connector ? " from " + connector : " for offline editing"}.`);
            return snapshot();
        } catch (error) {
            if (revision !== order) throw stale();
            cancelLoad();
            notify(error.message, "error");
            throw error;
        }
    }

    async function replaceSource(action, {rebindConnector = null} = {}) {
        // A newer read advances the revision even while both snapshots are empty.
        const order = revision;
        const check = () => {
            if (order !== revision) throw stale();
        };
        const isSameConnectorRebind = Boolean(
            rebindConnector &&
            selector.value === original?.origin?.connector &&
            rebindConnector === original?.origin?.connector
        );
        if (hasEdits() && !isSameConnectorRebind) {
            const choice = await ui.dialog({
                title: "Switch source?",
                message: "Reviewed edits stay in Saved copies until this tab is closed or reloaded.",
                actions: [{label: "Cancel", value: null},
                    {label: "Continue", id: "replace-document", value: "replace"}],
            });
            if (choice !== "replace" || order !== revision) return;
        }
        try {
            return await action(check);
        } catch (error) {
            if (error?.name === "StaleReview") return;
            throw error;
        }
    }

    function loadConnector(name, expected = null) {
        if (typeof name !== "string" || !name || !connectors.includes(name)) {
            invalidate();
            throw new Error("Select an available connector and read it again.");
        }
        selector.value = name;
        return load(name, () => post("/api/read/" + encodeURIComponent(name), {}), name, expected);
    }

    function modelProfileNote(profile, digest) {
        const slots = profile?.default_extensions;
        const modelLabel = /^(?:CID[0-9A-F]{4}(?:-[0-9A-F]{2}){3}|(?!CID)[A-Z]{3}[0-9A-F]{4})$/;
        if (typeof profile?.model !== "string" || !modelLabel.test(profile.model) ||
            !validDigest(profile.original_sha256) ||
            profile.candidate_sha256 !== digest || !Array.isArray(slots) || !slots.every((index, i) =>
                Number.isInteger(index) && index > (slots[i - 1] ?? 0) && index <= 7))
            throw new Error("The model profile does not match the candidate EDID.");
        return "Model profile · " + profile.model + " · Default blocks · " + (slots.join(", ") || "None") +
            ". The offline source is the complete candidate." +
            (slots.length ? " Only model installation substitutes the listed blocks." : "");
    }

    async function readDocumentFile(file, inspect = false) {
        const body = new FormData();
        body.append("file", file);
        const result = await request(inspect ? "/api/parse" : "/api/import", {method: "POST", body});
        if ("model_profile" in result) {
            const {digest} = await hashEdid(result.edid_hex);
            if (result.origin?.connector !== null || result.origin.model_profile !== true ||
                result.origin.original_sha256 !== digest ||
                result.document?.sha256 !== digest)
                throw new Error("A model profile must open as an offline candidate.");
            result.profileNote = modelProfileNote(result.model_profile, digest);
        }
        return result;
    }

    function loadFile(file) {
        if (!(file instanceof File)) throw new Error("Choose an EDID file or model profile.");
        return load(null, () => readDocumentFile(file, true), file.name);
    }

    async function reviewSelection(selection, removals = []) {
        const order = revision;
        const check = () => {
            if (revision !== order || loading || trials.busy()) throw stale();
            if (selection.some(d => !connectors.includes(d.original.origin.connector))) {
                throw new Error("A selected display is unavailable. Refresh the list and try again.");
            }
        };
        preparingBatch = true;
        updateControls();
        notify("Checking the selected displays against their originals…");
        try {
            const snapshots = await drafts.prepareBatch(selection, order, check, removals, connector => {
                if (connector && original?.origin?.connector === connector) invalidate();
            });
            check();
            const activeSnap = original?.origin?.connector
                ? snapshots.find(s => s.origin.connector === original.origin.connector)
                : null;
            if (activeSnap && activeSnap.original_hex !== original.edid_hex) invalidate();
            notify(removals.length ? "Selected displays verified. Review startup changes before saving." :
                "Selected displays verified. Review the proposed edits before testing them.");
            bound = false;
            updateControls();
            await api.batch.review(snapshots, removals);
        } finally {
            preparingBatch = false;
            updateControls();
        }
    }

    function sessionBusy() {
        return loading || preparingBatch || trials.busy() || api.recovery?.busy();
    }

    function fileBlocked() {
        return preparingBatch || trials.busy();
    }

    async function cancelAll() {
        if (sessionBusy() || reviewOpen) throw new Error("Finish the current action before clearing this tab’s work.");
        const order = revision;
        const marked = api.statusBar.marked();
        const content = ui.node("div");
        const changes = ["all edit history", "copied timings, resolution sets and extension blocks"];
        if (drafts.size) changes.push(drafts.size === 1 ? "1 saved copy" : drafts.size + " saved copies");
        if (marked.length) changes.push(marked.length === 1 ? "1 removal mark" : marked.length + " removal marks");
        content.append(ui.node("p", "This clears " + new Intl.ListFormat("en").format(changes) + " from this tab."));
        if (marked.length) content.append(ui.node("p", "Installations kept · " + marked.map(r => r.connector).join(", ")));
        if (current) content.append(ui.node("p", "The open editor will return to its unmodified copy."));
        const answer = await ui.dialog({
            title: "Clear all tab work?", content,
            message: "This cannot be undone. Files, displays, saved installations and trials stay unchanged.",
            actions: [{label: "Keep editing", value: null},
                {label: "Clear all tab work", id: "confirm-cancel-all", value: "discard", danger: true}],
        });
        if (answer !== "discard") return;
        if (order !== revision || sessionBusy() || reviewOpen) throw stale();
        drafts.clear();
        ui.clearHistory();
        api.statusBar.clearMarks();
        current = original;
        revision++;
        announce("edid-workspace-cancelled");
        refresh();
        notify("Edits, history, copied items and removal marks cleared from this tab.");
    }

    async function showDrafts() {
        const order = revision;
        const check = () => {
            if (revision !== order || loading || preparingBatch) throw stale();
        };
        check();
        const choice = await drafts.choose(key, connectors, trials.busy(), false);
        if (!choice) return;
        const {action, draft, selection} = choice;
        if (action === "unmark") {
            check();
            if (!api.statusBar.mark(draft.connector, draft.installation_id, false)) throw stale();
            notify("Removal mark cleared for " + draft.connector + ". Saved edits are unchanged.", "info", {preserveAlert: true});
            return;
        }
        if (action === "remove") {
            check();
            if (sessionBusy()) throw new Error("Finish the current action before reviewing removals.");
            return api.recovery.reviewMarked(choice.removals);
        }
        if (action === "review") {
            check({requireNoPending: true});
            if (trials.isUnknown?.()) throw new Error("Recheck trials in the bottom bar before reviewing other displays.");
            if (trials.busy()) throw new Error("Check the current trial before reviewing other displays.");
            return reviewSelection(selection, choice.removals);
        }
        if (action === "resume") {
            check({requireNoPending: true});
            return loadConnector(draft.original.origin.connector, draft);
        }
        if (action === "review-install") {
            check({requireNoPending: true});
            await loadConnector(draft.original.origin.connector, draft);
            openInstallReview();
            return;
        }
        if (action === "discard") {
            check();
            const answer = await ui.dialog({title: "Discard this saved copy?",
                message: `Remove the reviewed edits and history for ${draft.name} from this tab. The display is unchanged.`,
                actions: [{label: "Cancel", value: null}, {label: "Discard copy", value: "discard", danger: true}]});
            if (answer !== "discard") return;
            check();
            drafts.discard(draft.key);
            if (key === draft.key) current = original;
            revision++;
            refresh();
            notify("Saved copy and its history removed from this tab.");
        } else if (action === "offline") {
            check({requireNoPending: true});
            leaveSource();
            key = draft.key;
            sourceName = draft.name;
            original = draft.original;
            current = draft.data;
            revision++;
            refresh();
            notify(current.review.changed ?
                "Saved copy open offline. Export to keep a file or read the display to verify it." :
                Object.keys(current.excludedProperties || {}).length ?
                    "Saved copy open offline. Excluded property values stay in this tab." :
                    "Saved copy open offline. Only saved extension restore points differ. These stay in this tab.");
        }
    }

    async function reviewReference(reference, input, operations) {
        fresh(reference);
        const response = await reviewPost(reference, "/api/modify", {
            original_hex: reference.original_hex, origin: reference.origin,
            edid_hex: input.edid_hex, modifications: operations,
        });
        return checkedEdit(response, original, input, operations);
    }

    async function reviewed(reference, data, operations, pending) {
        const before = reference.data.edid_hex;
        let diff = data.diff;
        if (pending === null) {
            diff = await reviewPost(reference, "/api/diff", {original_hex: before, modified_hex: data.edid_hex});
            data = freeze({...data, diff});
        }
        const overallDiff = before === reference.original_hex ? diff : await reviewPost(reference, "/api/diff", {
            original_hex: reference.original_hex, modified_hex: data.edid_hex,
        });
        fresh(reference);
        const changed = !sameCopy(reference.data, data);
        const resetNotice = changed && before === data.edid_hex ?
            sameProperties(reference.data, data) ? "Only saved extension restore points will change." :
                "The saved choices in this tab will change. The EDID bytes stay the same." : "";
        const preview = freeze({
            ...reference, data, before_hex: before, overallDiff, operations, pending, changed, resetNotice,
        });
        tickets.add(preview);
        return preview;
    }

    function includeRetainedText(packet, reference) {
        const saved = reference.data.excludedProperties;
        if (saved?.name) packet.retained_name = saved.name.value;
        if (saved?.serial) packet.retained_serial = saved.serial.value;
    }

    function fitPastedProperties(data) {
        // A later timing edit may have freed slots since the source's choices
        // were saved. Use the actual recipient layout and only its own text.
        const include = [];
        const params = {include, cru_inclusion: true};
        let present = 0;
        for (const [key, tag, field] of propertyFields) {
            if (data.document.base.descriptors.some(d => d.tag === tag)) {
                present++;
            } else {
                const held = data.excludedProperties[key];
                if (!held?.include) continue;
                params[field] = held.value;
            }
            include.push(key);
        }
        if (include.length === present) return null;
        params.omit = include.slice(present + data.document.free_descriptors);
        return {type: "set_property_inclusion", params};
    }

    async function prepare(operations = [], pastedChoices = null, {includePending = true} = {}) {
        const reference = snapshot();
        if (!reference) throw new Error("Read a display or open a file first.");
        if (!Array.isArray(operations)) throw new Error("Edit operations must be an ordered list.");
        const pending = [];
        const steps = [...pending, ...structuredClone(operations)];
        const copy = steps.length === 1 && steps[0]?.type === "copy_resolutions" && steps[0].params;
        if (copy?.match_descriptors || copy?.cru_mask) includeRetainedText(copy, reference);
        const input = copy?.cru_mask && pastedChoices ? {...reference.data, pastedChoices} : reference.data;
        let data = await reviewReference(reference, input, steps);
        if (input.pastedChoices && data.document.free_descriptors) {
            const fit = fitPastedProperties(data);
            if (fit) {
                steps.push(fit);
                // Review both changes together against the unmodified input.
                data = await reviewReference(reference, input, steps);
            }
        }
        return reviewed(reference, data, steps, includePending ? JSON.stringify(pending) : null);
    }

    async function preparePlan(plan) {
        const reference = snapshot();
        if (!reference) throw new Error("Read a display or open a file first.");
        const body = new FormData();
        const packet = {edid_hex: reference.data.edid_hex, original_hex: reference.original_hex, origin: reference.origin};
        body.set("document", new Blob([JSON.stringify(packet)], {type:"application/json"}), "document.json");
        body.set("plan", plan, "plan.json");
        const reply = await reviewPost(reference, "/api/modify", body);
        if (!Array.isArray(reply.applied) || !reply.applied.every(name=>typeof name === "string"))
            throw new Error("The server did not identify the reviewed operations.");
        const operations = reply.applied.map(type=>({type}));
        const data = checkedEdit(reply, original, reference.data, operations);
        return reviewed(reference, data, operations, JSON.stringify([]));
    }

    function timingLinksOnly(ext, before, after) {
        // Use the original record boundaries. A native resolution has one
        // reference, a video preference list can have several.
        if (ext.tag !== 2 && ext.tag !== 0x70) return false;
        const records = ext.tag === 2 ? ext.records : ext.records.flatMap(row => row.children);
        const positions = new Set();
        for (const row of records) {
            if (row.tag !== 7) continue;
            const tag = row.payload.slice(0, 2);
            if (tag !== "08" && tag !== "0d") continue;
            const size = tag === "08" ? 3 : row.size;
            for (let i = 2; i < size; i++) positions.add(row.offset + i);
        }
        const bytes = hex => hex.match(/../g).map(pair => Number.parseInt(pair, 16));
        const old = bytes(before), next = bytes(after);
        const section = ext.tag === 0x70 ? 5 + old[2] : -1;
        const validSum = values => values.reduce((sum, n) => sum + n, 0) % 256 === 0;
        if (!validSum(next) || (section >= 0 && !validSum(next.slice(1, section + 1)))) return false;
        // DTDs and CTA Type VII/X timings have separate ordinal ranges.
        const family = n => n >= 129 && n <= 144 ? 1 : n >= 145 && n <= 160 ? 2 : 0;
        return old.every((n, i) => n === next[i] || i === 127 || i === section ||
            (positions.has(i) && family(n) !== 0 && family(n) === family(next[i])));
    }

    function checkedRelinks(input, hex, copied) {
        const before = input.edid_hex;
        if (typeof hex !== "string" || hex.length !== before.length || !/^[0-9a-f]+$/.test(hex) ||
            hex.slice(0, 256) !== before.slice(0, 256))
            throw new Error("The copy changed the base or extension count.");
        const relinked = [];
        for (const ext of input.document.extensions) {
            if (copied.includes(ext.index)) continue;
            const start = ext.index * 256;
            const local = before.slice(start, start + 256), updated = hex.slice(start, start + 256);
            if (local === updated) continue;
            if (!timingLinksOnly(ext, local, updated))
                throw new Error("The copy changed data outside the listed extension blocks.");
            relinked.push(ext.index);
        }
        return relinked;
    }

    async function importWithContext(reference, file, context, block) {
        fresh(reference);
        const body = new FormData();
        const packet = {original_hex: reference.original_hex, origin: reference.origin};
        if (["replace_extensions", "cru_file_copy", "cru_indexed_copy", "cru_extension_copy"].includes(context)) {
            packet.edid_hex = reference.data.edid_hex;
            packet.review_token = reference.data.review_token;
        }
        if (context === "cru_file_copy") includeRetainedText(packet, reference);
        if (context === "cru_extension_copy") {
            packet.source_index = block.sourceIndex;
            packet.index = block.index;
        }
        body.set(context, new Blob([JSON.stringify(packet)], {type:"application/json"}), context + ".json");
        body.set("file", file);
        return reviewPost(reference, "/api/import", body);
    }

    function coversExtensions(count, copied, defaults) {
        const valid = rows => Array.isArray(rows) && rows.every((index, i) =>
            Number.isInteger(index) && index > (rows[i - 1] ?? 0) && index <= count);
        return Number.isInteger(count) && count > 0 && valid(copied) && valid(defaults) &&
            copied.length + defaults.length === count && defaults.every(index => !copied.includes(index));
    }

    async function prepareOverride(operation, file) {
        const copy = operation === "copy_extensions";
        const complete = operation === "import_complete_edid";
        const replace = operation === "replace_extensions";
        const context = complete ? "complete" : copy || replace ? operation : "defaults";
        const reference = snapshot();
        if (context === "defaults" && reference?.origin.model_profile)
            throw new Error("Open an independent original EDID to resolve default blocks.");
        if (!reference || (!replace && hasEdits()))
            throw new Error("Use the unedited original. Save your edits before resetting.");
        const reply = await importWithContext(reference, file, context);
        const data = checked(reply, reference.origin.connector, reference);
        const unchanged = index => data.edid_hex.slice(index * 256, (index + 1) * 256) ===
            reference.original_hex.slice(index * 256, (index + 1) * 256);
        if (replace) {
            const count = data.document.extensions.length;
            const copied = data.copied_blocks, restored = data.restored_blocks;
            if (!coversExtensions(count, copied, restored) || (reference.origin.model_profile && restored.length) ||
                !restored.every(unchanged) ||
                data.edid_hex.slice(0, 252) !== reference.data.edid_hex.slice(0, 252) ||
                data.document.effective_extension_count !== count)
                throw new Error("The replacement changed the working base or failed to account for every extension.");
        }
        if (complete || replace) {
            // A replacement can move or add blocks. Only an exact
            // match in its original slot gives an extension a known Reset target.
            const blockOrigins = data.document.extensions.map(ext =>
                unchanged(ext.index) ? original.blockOrigins[ext.index - 1] : null);
            const retained = replace ? excludedProperties(reference.data, data) : {};
            return reviewed(reference, {...data, blockOrigins, excludedProperties: retained},
                [{type:operation}], JSON.stringify([]));
        }
        const indices = copy ? data.copied_blocks : data.restored_blocks;
        if (!Array.isArray(indices) || !indices.length || !indices.every((index, i) =>
            Number.isInteger(index) && index > (indices[i-1] ?? 0) && index * 128 < data.size_bytes))
            throw new Error("The server did not identify the extension blocks.");
        // A copy edits existing slots. A partial override supplies its own base
        // and extensions, so only its restored defaults have known Reset targets.
        let blockOrigins = reference.data.blockOrigins;
        if (copy) {
            const relinked = checkedRelinks(reference.data, data.edid_hex, indices);
            if (!Array.isArray(data.relinked_blocks) || data.relinked_blocks.length !== relinked.length ||
                relinked.some((index, i) => data.relinked_blocks[i] !== index))
                throw new Error("The copy did not identify the retained blocks with updated timing references.");
        } else {
            if (!indices.every(unchanged))
                throw new Error("The restored extension blocks do not match the loaded original.");
            if (data.edid_hex !== reference.original_hex)
                blockOrigins = data.document.extensions.map(ext =>
                    indices.includes(ext.index) ? original.blockOrigins[ext.index - 1] : null);
        }
        return reviewed(reference, {...data, blockOrigins}, [{type:operation}], JSON.stringify([]));
    }

    function verifyPreview(preview) {
        if (!tickets.has(preview)) throw new Error("Review these changes before applying them.");
        fresh(preview);
        if (preview.pending !== null && preview.pending !== "[]") throw stale();
    }

    async function commit(preview) {
        verifyPreview(preview);
        if (!preview.data.review.can_draft) throw new Error(preview.data.review.draft_errors.join(" "));
        tickets.delete(preview);
        const previous = current;
        current = preview.data;
        revision++;
        try {
            refresh();
        } catch (error) {
            current = previous;
            refresh();
            throw error;
        }
        if (preview.changed) ui.remember(snapshot(), preview.operations);
        notify(preview.origin.model_profile ? "Changes applied in this browser. Reset restores the profile candidate." :
            "Changes applied in this browser. The original remains available through Reset.");
    }

    async function showPreview(preview, fileName) {
        verifyPreview(preview);
        const result = await ui.showPreview(preview, fileName);
        if (result) verifyPreview(preview);
        return result;
    }

    async function reviewChanges() {
        if (reviewOpen) return;
        const reference = snapshot();
        if (!reference) throw new Error("Read a display or open a file first.");
        reviewOpen = true;
        try {
            const diff = await reviewPost(reference, "/api/diff", {
                original_hex: reference.original_hex,
                modified_hex: reference.data.edid_hex,
            });
            fresh(reference);
            const content = ui.comparison(reference.data, diff);
            const message = !reference.data.review.changed && hasEdits()
                ? "Only the saved original baseline used by Reset changed. The active EDID bytes are unchanged."
                : !hasEdits()
                    ? "No changes from the loaded EDID yet."
                    : "Changes from the loaded EDID. Export or test on a display separately.";
            await ui.dialog({
                title: reference.origin.model_profile
                    ? "Changes from the profile candidate"
                    : "Changes from the original EDID",
                message,
                content,
                wide: true,
                actions: [{label: "Close", value: null}],
            });
        } finally {
            reviewOpen = false;
        }
    }

    async function reviewDisplayFile() {
        if (reviewOpen || !readyForDevice()) return;
        if (hasEdits()) throw new Error("Save your edits and reset the browser copy before reviewing a complete file.");
        const reference = snapshot();
        const picker = ui.node("input");
        picker.type = "file";
        picker.id = "review-file-input";
        picker.accept = $("file-input").accept.split(",").filter(type => type !== ".json").join(",");
        const label = ui.node("label", "Complete EDID file");
        label.append(picker);
        picker.addEventListener("change", () => { $("compare-file-btn").disabled = !picker.files.length; });
        reviewOpen = true;
        try {
            const action = await ui.dialog({
                title: "Review a file for " + reference.origin.connector,
                message: "Choose a complete EDID from this display. The editor will read it again and compare the " +
                    "whole file, including its identity and extensions. The display and boot settings stay unchanged.",
                content: label,
                actions: [{label: "Cancel", value: null},
                    {label: "Compare file", id: "compare-file-btn", value: "review", disabled: true}],
            });
            if (action !== "review") return;
            fresh(reference);
            if (!readyForDevice()) throw stale();
            const file = picker.files[0];
            let preview;
            try {
                preview = await prepareOverride("import_complete_edid", file);
            } catch (error) {
                fresh(reference);
                if (error.status === 409) invalidate();
                throw error;
            }
            if (!readyForDevice()) throw stale();
            if (await showPreview(preview, file.name)) {
                if (!readyForDevice()) throw stale();
                await commit(preview);
            }
        } finally {
            reviewOpen = false;
        }
    }

    async function reviewDelivery(replacementId = "") {
        const reference = snapshot();
        if (!readyForDevice()) throw new Error("Read this connector to bind the current display before continuing.");
        const active = reference.data;
        if (!active.review.changed) throw new Error("No changes are ready to apply.");
        const eligible = review => review.can_activate ||
            (review.can_experimental_activate && !review.replacement_id) ||
            Boolean(replacementId && review.replacement_id === replacementId);
        if (!eligible(active.review)) {
            const errs = active.review.hard_blocking_errors?.length
                ? active.review.hard_blocking_errors
                : active.review.activation_errors;
            throw new Error(errs.join(" "));
        }
        // A previous device request might have consumed the review. Never retry a mutation.
        const data = await reviewReference(reference, active, []);
        if (!readyForDevice() || data.edid_hex !== active.edid_hex ||
            !eligible(data.review) || !data.review.changed) throw stale();
        const payload = freeze({original_hex: reference.original_hex, origin: reference.origin,
            edid_hex: data.edid_hex, review_token: data.review_token});
        return {payload, data};
    }

    async function delivery(replacementId) {
        return (await reviewDelivery(replacementId)).payload;
    }

    async function hashEdid(hex) {
        if (typeof hex !== "string" || hex.length > 65536 || !/^(?:[0-9a-f]{256})+$/.test(hex))
            throw new Error("The EDID bytes are incomplete. Check the display sources again.");
        const bytes = Uint8Array.from(hex.match(/../g), pair => Number.parseInt(pair, 16));
        return {bytes, digest: await digestOf(bytes)};
    }

    async function digestOf(bytes) {
        const hash = await crypto.subtle.digest("SHA-256", bytes);
        return Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, "0")).join("");
    }

    async function verifiedBytes(hex, expected) {
        const {bytes, digest} = await hashEdid(hex);
        if (digest !== expected) throw new Error("The stored bytes do not match the expected EDID. Read the source again.");
        return bytes;
    }

    function reviewSpeakerRepairs(report, content) {
        if (!Array.isArray(report.speaker_repairs) || report.checksums?.length) {
            throw new Error("Recover only one kind of file damage at a time.");
        }
        content.append(ui.node("p", "CRU keeps the first 20 speaker bits. This discards the following data " +
            "from oversized allocations and repacks their blocks. Keep the original file.", "workspace-warning"));
        for (const {block, before, records} of report.speaker_repairs) {
            if (!Number.isInteger(block) || block < 1 || typeof before !== "string" ||
                !Array.isArray(records) || !records.length) {
                throw new Error("The speaker repair response is incomplete.");
            }
            const after = report.draft_hex.slice(block * 256, block * 256 + 256);
            for (const {offset, discarded, cleared_mask} of records) {
                content.append(ui.node("p", "Block " + block + " · byte " + offset + " · Discard hex " +
                    String(discarded).toUpperCase() + " · Clear byte 3 mask 0x" +
                    Number(cleared_mask).toString(16).padStart(2, "0").toUpperCase()));
            }
            const details = ui.node("details");
            details.append(ui.node("summary", "Compare block " + block + " before and after repair"),
                ui.node("p", "Original " + before, "workspace-digest"),
                ui.node("p", "Draft " + after, "workspace-digest"));
            content.append(details);
        }
    }

    function reviewRecoveredCopy(report, draft, inputSize, content) {
        const {kind, copies, checksums} = report;
        if (inputSize !== report.input_bytes || draft.length !== report.size_bytes ||
                report.can_activate !== false || report.speaker_repairs)
            throw new Error("The recovery preview does not match the selected file.");
        if (kind === "missing-checksum") {
            const [item] = Array.isArray(checksums) ? checksums : [];
            if (!item || copies !== 1) throw new Error("The missing checksum does not match the final extension.");
            content.append(ui.node("p", "Missing final checksum · block " + item.block + " · byte " + item.offset +
                " · Append " + item.computed + ". All earlier bytes stay unchanged."));
            return;
        }
        const names = new Map([
            ["duplicate-base", "Matching base blocks"],
            ["repeated-inf", "Repeated monitor INF copies"],
            ["repeated-slot", "Matching EDID slots in the installer"],
        ]);
        if (!names.has(kind) || !Number.isInteger(copies) || copies < 2 || checksums?.length)
            throw new Error("The file does not identify one unambiguous copy.");
        content.append(ui.node("p", names.get(kind) + " · " + copies + " found. " +
            "Download one complete " + draft.length + "-byte EDID as a separate file."));
        if (kind === "duplicate-base")
            content.append(ui.node("p", "Only the complete base is retained. A second base is not an extension."));
        if (kind === "repeated-slot")
            content.append(ui.node("p", "Only the EDID data was read. The installer was never run."));
    }

    function reviewCopiedBlock(reference, block, report, content) {
        const {source, sourceIndex, index} = block;
        const incoming = source.slice(256 * sourceIndex, 256 * (sourceIndex + 1));
        const parts = report.draft_hex.match(/.{256}/g).slice(1);
        const data = parts.filter(hex => !hex.startsWith("f0"));
        const before = reference.data.document.extensions.filter(ext => ext.tag !== 240);
        const add = index === undefined;
        // Count data slots independently of generated maps. An existing identical block cannot prove insertion.
        const later = before.findIndex(ext => ext.tag === 0x70 && (incoming.startsWith("02") ||
            (incoming.startsWith("70") && Number.parseInt(incoming[2], 16) < Number.parseInt(ext.raw[2], 16))));
        const copied = add ? data[later < 0 ? before.length : later] : parts[index - 1];
        if (report.source_index !== sourceIndex || report.index !== (index ?? null) ||
            typeof report.draft_hex !== "string" ||
            report.draft_hex.slice(0, 252) !== reference.data.edid_hex.slice(0, 252) ||
            data.length !== before.length + Number(add) || copied !== incoming) {
            throw new Error("The draft does not contain the requested block in the reviewed layout.");
        }
        content.append(ui.node("p", (add ? "Insert a new block" : "Replace block " + index) +
            " with all 128 bytes of " + block.label + ". Check the extension order, counts and timing links.",
            "workspace-message"));
        if (incoming.startsWith("10")) {
            if (incoming.slice(8, 10) !== "00" && reference.data.document.base.standard_timings.length < 8) {
                content.append(ui.node("p", "If this block includes VTB standard timings, ensure all eight base " +
                    "standard timing slots are filled before checked export or display use.", "workspace-warning"));
            }
        } else {
            content.append(ui.node("p", "This includes any HDMI physical address and display identifiers in " +
                "that block. They may belong to a different input or display.", "workspace-warning"));
        }
    }

    function reviewDraftSlots(reference, report, draft, content, indexed) {
        const {copied_blocks: copied, default_extensions: defaults, declared_count: count, complete} = report;
        // Only a visible HF-EEODB in the first CTA can carry the count instead of byte 126.
        const hdmi = draft[128] === 2 && draft[129] >= 3 && draft[130] >= 7 && draft[130] <= 127 &&
            draft[132] === 0xe2 && draft[133] === 0x78;
        if (!Number.isInteger(count) || !Array.isArray(copied) || !Array.isArray(defaults) ||
            count > 7 || !coversExtensions(count, copied, defaults) ||
            complete !== (defaults.length === 0) || Boolean(report.diff) !== complete ||
            (indexed && report.draft_hex.slice(0, 252) !== reference.data.edid_hex.slice(0, 252)) ||
            draft[126] !== (hdmi ? 1 : count) || (hdmi && draft[134] !== count) ||
            draft.length !== ((copied.at(-1) ?? 0) + 1) * 128) {
            throw new Error("The draft does not match the working base and declared extension positions.");
        }
        for (let i = 0; i < draft.length / 128; i++) {
            const block = draft.subarray(i * 128, (i + 1) * 128);
            if ((block.reduce((a, b) => a + b, 0) & 255) || (i && block.some(Boolean) !== copied.includes(i))) {
                throw new Error("The draft has unexpected bytes or a bad checksum in block " + i + ".");
            }
        }
        content.append(ui.node("p", (indexed ? "The draft keeps the working base and declares " :
            "The draft declares ") + count +
            (count === 1 ? " extension." : " extensions."), "workspace-message"),
            ui.node("p", "Copied blocks · " + (copied.join(", ") || "None")),
            ui.node("p", "Default blocks · " + (defaults.join(", ") || "None")));
        if (indexed && copied.length) content.append(ui.node("p", "Copied blocks include any HDMI physical address and " +
            "display identifiers from the file. They may belong to another display or input.", "workspace-warning"));
        if (!complete) content.append(ui.node("p", "This file is incomplete. Open the matching original and " +
            "choose Resolve defaults to restore the omitted blocks before use.", "workspace-warning"));
    }

    async function reviewCruFile(reference, file, {block, clipboard, indexed = false} = {}) {
        if (reviewOpen) return;
        const clip = block || clipboard;
        const checkSource = () => {
            fresh(reference);
            if (clip && !clip.current()) throw stale();
        };
        reviewOpen = true;
        try {
            if (clip) {
                const {bytes} = await hashEdid(clip.source);
                file = new File([bytes], "clipboard-edid.bin", {type:"application/octet-stream"});
            }
            const context = indexed ? "cru_indexed_copy" : block ? "cru_extension_copy" : "cru_file_copy";
            checkSource();
            const report = await importWithContext(reference, file, context, block);
            // A partial donor has no complete EDID digest or comparison. Every missing slot is reviewed instead.
            const partial = !indexed && !clip && report.complete === false;
            const slots = indexed || partial;
            if (report.can_activate !== false || ["review_token", "review", "origin", "connector", "edid_hex"]
                .some(key => key in report) || report.target_sha256 !== reference.data.document.sha256 ||
                (slots ? "donor_sha256" in report || "model_profile" in report :
                    !validDigest(report.donor_sha256) || !report.diff || "default_extensions" in report) ||
                (clip && report.donor_sha256 !== report.input_sha256) ||
                report.input_sha256 !== await digestOf(await file.arrayBuffer()))
                throw new Error("The draft does not match the selected files. Select the source again.");
            const draft = await verifiedBytes(report.draft_hex, report.draft_sha256);
            const content = ui.node("div");
            if ("model_profile" in report && validDigest(report.donor_sha256)) {
                const note = modelProfileNote(report.model_profile, report.donor_sha256);
                content.append(ui.node("p", note, "workspace-message"));
            }
            if (block) reviewCopiedBlock(reference, block, report, content);
            else if (!indexed) {
                const recipient = await verifiedBytes(reference.data.edid_hex, report.target_sha256);
                // Before byte 35 only digital 1.4 depth/color and the fitted range bit may change.
                const digital = recipient[19] === 4 && (recipient[20] & 0x80);
                if (recipient.subarray(0, 35).some((value, index) => {
                    const allowed = index === 20 && digital ? 0x70 : index === 24 ? (digital ? 0x19 : 1) : 0;
                    return (draft[index] ^ value) & ~allowed;
                })) throw new Error("The draft does not match the working display.");
                if (clipboard) {
                    if (report.draft_hex.slice(256) !== clipboard.source.slice(256))
                        throw new Error("The draft does not match the copied extensions or working display.");
                    content.append(ui.node("p", "This offline file uses only the EDID bytes saved when you copied " +
                        clipboard.label + ". Later edits and the paste options do not affect this copy."));
                }
                content.append(ui.node("p", "The draft keeps the working EDID’s base identity. " +
                    "The file chooses whether to include the name and text serial. Their values come from this tab, " +
                    "including previously excluded text.", "workspace-message"),
                    ui.node("p", "The file supplies " +
                    "timings and their image sizes, manufacturer timing bits and " +
                    (partial ? "the supplied extensions" : "complete extensions") + ", including any HDMI physical " +
                    "address. These values may belong to another display or input.", "workspace-warning"));
            }
            if (slots) reviewDraftSlots(reference, report, draft, content, indexed);
            const techBlock = renderTechnicalBlock([
                {label: "Working EDID SHA-256", value: report.target_sha256, copyLabel: "Copy"},
                {label: file.name + " SHA-256", value: report.input_sha256, copyLabel: "Copy"},
                !slots && validDigest(report.donor_sha256) && report.donor_sha256 !== report.input_sha256
                    ? {label: "Decoded EDID SHA-256", value: report.donor_sha256, copyLabel: "Copy"} : null,
                {label: "Draft SHA-256", value: report.draft_sha256, copyLabel: "Copy"},
            ], {open: capabilities?.polkit_available !== true, summary: "Technical details & checksums"});
            if (techBlock) content.append(techBlock);
            if ((!slots || report.complete) && report.diff) content.append(ui.comparison(null, report.diff));
            checkSource();
            const choice = await ui.dialog({
                title: indexed ? "Review CRU indexed file copy" : block ? "Review exact block copy" :
                    clipboard ? "Review CRU clipboard file copy" : "Review CRU file copy", content, wide:true,
                message: "Download a separate offline draft. Your working document and display settings stay unchanged.",
                actions: [{label:"Cancel", value:null},
                    {label:"Download offline draft", id:"download-cru-file", value:"save"}],
            });
            if (choice === "save") {
                checkSource();
                ui.download(new Blob([draft], {type:"application/octet-stream"}),
                    indexed ? "edid-cru-indexed-draft.bin" : block ? "edid-cru-block-draft.bin" : "edid-cru-copy-draft.bin");
            }
        } catch (error) {
            // A late failure belongs to the same display and clipboard as a successful review.
            checkSource();
            throw error;
        } finally {
            reviewOpen = false;
        }
    }

    async function recoverFile(file) {
        if (reviewOpen) return;
        reviewOpen = true;
        try {
            const body = new FormData();
            body.set("file", file);
            const report = await request("/api/import/recovery", {method:"POST", body});
            if (await digestOf(await file.arrayBuffer()) !== report.input_sha256)
                throw new Error("The file changed during the check. Select it again.");
            const content = ui.node("div");
            content.append(ui.node("p", file.name + " · " + file.size + " input bytes"));
            for (const issue of report.issues) content.append(ui.node("p", issue, "workspace-warning"));
            let draft;
            if (report.can_repair) {
                draft = await verifiedBytes(report.draft_hex, report.draft_sha256);
                if (report.kind) {
                    reviewRecoveredCopy(report, draft, file.size, content);
                } else {
                    if (report.speaker_repairs?.length) reviewSpeakerRepairs(report, content);
                    for (const {block, offset, stored, computed} of report.checksums || []) {
                        content.append(ui.node("p", "Block " + block + " · byte " + offset + " · " + stored + " → " + computed));
                    }
                }
                content.append(ui.node("p", "A valid checksum cannot establish that the data is intact. " +
                    "Compare this offline draft with a fresh read before using it.", "workspace-warning"));
            } else {
                content.append(ui.node("p", report.issues.length ?
                    "No available repair produces a complete draft." : "No checksum corrections are needed."));
            }
            const techBlock = renderTechnicalBlock([
                {label: "Input SHA-256", value: report.input_sha256, copyLabel: "Copy"},
                draft ? {label: "Draft SHA-256", value: report.draft_sha256, copyLabel: "Copy"} : null,
            ], {open: capabilities?.polkit_available !== true, summary: "Technical details & checksums"});
            if (techBlock) content.append(techBlock);
            const choice = await ui.dialog({
                title: "Review file recovery", content, wide:true,
                message: "Your current document, original file and display settings stay unchanged.",
                actions: draft ? [{label:"Cancel", value:null},
                    {label:"Download offline draft", id:"download-recovery", value:"save"}] : undefined,
            });
            if (choice === "save" && draft)
                ui.download(new Blob([draft], {type:"application/octet-stream"}), "edid-recovered-draft.bin");
        } finally {
            reviewOpen = false;
        }
    }

    async function saveOriginal() {
        const source = snapshot();
        fresh(source);
        const profile = source.origin.model_profile;
        const digest = source.origin.original_sha256;
        const bytes = await verifiedBytes(source.original_hex, digest);
        fresh(source);
        const content = ui.node("div");
        content.append(ui.node("p", profile
            ? "This binary contains the complete profile candidate. Default slots have not been replaced. " +
                "Keep a separate original EDID from the display to resolve defaults."
            : source.origin.connector
            ? "Linux may have already applied an override when you read this display."
            : "The binary contains the EDID decoded from the file you opened."));
        content.append(ui.node("p", "Keep this copy private. It may contain a serial number. Saving it does not check compatibility or approve installation."));
        content.append(ui.node("p", `${bytes.length} bytes`));
        const techBlock = renderTechnicalBlock([
            {label: "SHA-256", value: digest, copyLabel: "Copy"},
        ], {open: capabilities?.polkit_available !== true, summary: "Technical details & checksums"});
        if (techBlock) content.append(techBlock);
        const action = await ui.dialog({
            title: profile ? "Save profile candidate?" : "Save original EDID?",
            message: `Source · ${source.origin.connector || sourceName}. This copy excludes all browser edits.`,
            content, actions: [
                {label: "Cancel", value: null},
                {label: profile ? "Download candidate" : "Download original", id: "download-original", value: "save"},
            ],
        });
        if (action !== "save") return;
        fresh(source);
        ui.download(new Blob([bytes], {type: "application/octet-stream"}),
            profile ? "edid-profile-candidate.bin" : "edid-original.bin");
        notify((profile ? "Profile candidate" : "Original EDID") + " download requested. Your edits are unchanged.", "info", {preserveAlert: true});
    }

    async function exportFile() {
        const preview = await prepare([], null, {includePending: false});
        verifyPreview(preview);
        const options = await ui.chooseExport(preview);
        if (!options) return;
        verifyPreview(preview);
        const {data} = preview;
        const payload = {original_hex: preview.original_hex, origin: preview.origin,
            edid_hex: data.edid_hex, review_token: data.review_token, ...options};
        const blob = await exchange("/api/export", {method: "POST", body: JSON.stringify(payload)}, true)
            .finally(() => verifyPreview(preview));
        const binary = options.format === "bin" || options.format === "cru-bin";
        if (binary) {
            const bytes = new Uint8Array(await blob.arrayBuffer());
            const defaults = options.format === "cru-bin" ? (options.template_extensions || options.default_extensions || []) : [];
            const expected = await verifiedBytes(data.edid_hex, data.document.sha256);
            if (options.template_extensions) {
                // The declared count includes the missing blocks. Only one count and checksum can change.
                const hdmi = data.document.extension_override != null;
                const checksum = hdmi ? 255 : 127;
                expected[hdmi ? 134 : 126] = Math.max(data.document.extensions.length, ...defaults);
                expected[checksum] = -expected.subarray(checksum - 127, checksum).reduce((a, b) => a + b, 0);
            }
            // Only trailing defaults are omitted. Interior defaults occupy a full zero block.
            let size = data.size_bytes;
            while (defaults.includes(size / 128 - 1)) size -= 128;
            if (!bytes.length || bytes.length !== size || bytes.some((value, i) => defaults.includes(Math.floor(i / 128)) ?
                value !== 0 : value !== expected[i])) {
                throw new Error("The download did not match the reviewed EDID.");
            }
        }
        verifyPreview(preview);
        const prefix = options.template_extensions ? "edid-cru-template-draft" :
            options.default_extensions ? "edid-cru-defaults" :
            options.draft ? "edid-draft" : "edid-modified";
        ui.download(blob, `${prefix}.${binary ? "bin" : options.format}`);
        notify("Download requested. Browser edits have not changed.", "info", {preserveAlert: true});
    }

    function getConnectorIdentity(connector) {
        if (typeof connector !== "string" || !connector) return null;
        const info = identities.get(connector);
        if (!info) return null;
        const label = typeof info.label === "string" ? info.label : "";
        let displayId = typeof info.displayId === "string" ? info.displayId : "";
        let name = typeof info.name === "string" ? info.name : "";
        if (!displayId && !name && label) {
            const parts = label.split(" · ").map(part => part.trim()).filter(Boolean);
            const rest = parts[0] === connector ? parts.slice(1) : parts;
            const filtered = rest.filter(part =>
                !["connected", "disconnected", "unknown", "unreadable", "status unknown",
                    "no EDID reported", "permission denied", "EDID parse error", "EDID unreadable", "EDID unavailable"]
                    .includes(part));
            if (filtered.length >= 2) {
                displayId = filtered[0];
                name = filtered.slice(1).join(" · ");
            } else if (filtered.length === 1) {
                if (/^[A-Z]{3}[0-9A-F]{4}$/i.test(filtered[0])) displayId = filtered[0];
                else name = filtered[0];
            }
        }
        return Object.freeze({label, displayId, name});
    }

    async function exportDraft(preview) {
        verifyPreview(preview);
        const {data} = preview;
        const review = data?.review;
        if (!review?.can_draft) {
            throw new Error(review?.draft_errors?.join(" ") || "This copy cannot be exported as an offline draft.");
        }
        const payload = {
            original_hex: preview.original_hex,
            origin: preview.origin,
            edid_hex: data.edid_hex,
            review_token: data.review_token,
            format: "bin",
            draft: true,
        };
        const blob = await exchange("/api/export", {method: "POST", body: JSON.stringify(payload)}, true)
            .finally(() => verifyPreview(preview));
        const bytes = new Uint8Array(await blob.arrayBuffer());
        if (!bytes.length || bytes.length % 128 !== 0 || bytes.length !== data.size_bytes ||
            await digestOf(bytes) !== data.document.sha256) {
            throw new Error("The download did not match the reviewed EDID.");
        }
        verifyPreview(preview);
        ui.download(blob, "edid-draft.bin");
        notify("Offline draft download requested. Browser edits have not changed.", "info", {preserveAlert: true});
    }

    async function reset() {
        if (!current) return;
        const reference = snapshot();
        if (hasEdits()) {
            const action = await ui.dialog({title: "Reset edits?", message:
                "Discard pending and applied edits in this browser and restore the " +
                (reference.origin.model_profile ? "profile candidate" : "original EDID") +
                ". Device and boot settings are unchanged.",
            actions: [{label: "Cancel", value: null}, {label: "Reset", value: "reset"}]});
            if (action !== "reset") return;
        }
        fresh(reference);
        current = original;
        revision++;
        refresh();
        notify((reference.origin.model_profile ? "Profile candidate" : "Original EDID") + " restored in this browser.");
    }

    async function recall(reference, entry) {
        fresh(reference);
        const data = await reviewReference(reference, entry, []);
        if (data.edid_hex !== entry.edid_hex) throw stale();
        const preview = await reviewed(reference, data, [{type: "restore_history"}], null);
        if (await showPreview(preview)) await commit(preview);
    }

    function setMode(mode) {
        const expert = mode === "expert";
        if (expert && document.body.classList.contains("quick-fix-mode") &&
            typeof window.closeInlineWizard === "function") {
            Promise.resolve(window.closeInlineWizard({force: true})).catch(() => {});
        }
        document.body.classList.toggle("expert-mode", expert);
        document.body.classList.toggle("quick-fix-mode", !expert);
        for (const button of document.querySelectorAll("#mode-toggle [data-mode]")) {
            const active = (button.dataset.mode === "expert") === expert;
            button.classList.toggle("selected", active);
            button.setAttribute("aria-pressed", String(active));
        }
        const activeEl = document.activeElement;
        const hiddenFocus = !activeEl || activeEl === document.body || activeEl.getClientRects().length === 0;
        if (hiddenFocus) {
            if (expert) {
                $("mod-title")?.focus({preventScroll: true});
            } else {
                const target = document.querySelector("#guided-inline-panel:not([hidden]) #guided-inline-title") ||
                    $("guided-home-heading") || $("mode-toggle-quick");
                target?.focus({preventScroll: true});
            }
        }
        try { localStorage.setItem(modeKey, expert ? "expert" : "quick"); } catch (_) { /* Session-only mode. */ }
        announce("edid-mode-change");
        return true;
    }

    function openInstallReview() {
        const isExpert = document.body.classList.contains("expert-mode");
        const primary = $(isExpert ? "mod-persist-btn" : "guided-persist-btn");
        const fallback = $(isExpert ? "guided-persist-btn" : "mod-persist-btn");
        const btn = primary && !primary.hidden ? primary : fallback;
        if (!btn) return false;
        if (btn.disabled) {
            notify(btn.title || "Installation review is not currently available.", "warning");
            return false;
        }
        btn.click();
        return true;
    }

    function jumpToTarget(target) {
        const raw = typeof target === "string" ? target.trim().toLowerCase() : "";
        if (!raw) return false;
        if (raw === "install" || raw === "persist") return openInstallReview();
        const wizardMap = {
            vrr: "fix-vrr-range",
            freesync: "fix-vrr-range",
            hdr: "fix-hdr",
            refresh: "cap_refresh",
            color: "limit-color-depth",
            bit_depth: "limit-color-depth",
            depth: "limit-color-depth",
        };
        if (wizardMap[raw] && typeof window.launchWizard === "function" && current &&
            !document.body.classList.contains("expert-mode")) {
            window.launchWizard(wizardMap[raw]);
            return true;
        }
        if (!setMode("expert")) return false;
        return Boolean(api.organizer?.jumpTo?.(raw));
    }

    const ui = api.createWorkspaceUI({
        run, notify, recall, toggleSections: () => {}, historyChanged: updateControls,
    });
    const drafts = api.createWorkspaceDrafts({ui, post, checked, checkedEdit, sameCopy});
    const trials = api.createWorkspaceTrials({run, notify, snapshot, fresh, reviewDelivery, post, request, ui,
        readyForDevice, hasPending, invalidate, updateControls});

    const workspaceUi = Object.freeze({
        ...ui,
        showTopAlert: (...args) => ui.showTopAlert?.(...args),
        clearTopAlert: (...args) => ui.clearTopAlert?.(...args),
        formatFieldLabel: (...args) => ui.formatFieldLabel?.(...args),
        formatOperationLabel: (...args) => ui.formatOperationLabel?.(...args),
        formatDiffValue: (...args) => ui.formatDiffValue?.(...args),
        renderTechnicalDetails: (...args) => ui.renderTechnicalDetails?.(...args),
        copyButton: (...args) => ui.copyButton?.(...args),
        resolveDiffTooltipKey: (...args) => ui.resolveDiffTooltipKey?.(...args),
        undoLast: (...args) => ui.undoLast?.(...args),
    });

    async function loadProbeCandidate(entry) {
        const hex = typeof entry?.edid_hex === "string" ? entry.edid_hex.trim().toLowerCase() : "";
        if (!/^(?:[0-9a-f]{256})+$/.test(hex)) {
            throw new Error("Probe log entry does not contain a valid EDID copy.");
        }
        if (sessionBusy() || reviewOpen || candidateTrialActive) {
            notify("Finish the current action before loading a probe candidate.", "warning");
            return false;
        }
        const entryConnector = typeof entry?.connector === "string" ? entry.connector.trim() : "";
        const entryOriginal = typeof entry?.original_hex === "string" ? entry.original_hex.trim().toLowerCase() : "";
        if (entryConnector && original?.origin?.connector === entryConnector &&
            entryOriginal && original.edid_hex === entryOriginal && current) {
            const reference = snapshot();
            if (!reference) return false;
            if (current.edid_hex !== hex || Object.keys(current.excludedProperties || {}).length > 0) {
                const response = await reviewPost(reference, "/api/modify", {
                    original_hex: reference.original_hex,
                    origin: reference.origin,
                    edid_hex: hex,
                    modifications: [],
                });
                const validated = checked(response, original.origin.connector, original);
                if (validated.edid_hex !== hex) {
                    throw new Error("The server could not restore the exact probe candidate copy.");
                }
                const unchanged = index => validated.edid_hex.slice(index * 256, (index + 1) * 256) ===
                    original.edid_hex.slice(index * 256, (index + 1) * 256);
                const blockOrigins = validated.document.extensions.map(ext =>
                    ext.tag !== 240 && unchanged(ext.index) ? (original.blockOrigins[ext.index - 1] ?? null) : null);
                const nextCurrent = freeze({...validated, blockOrigins, excludedProperties: {}});
                const preview = await reviewed(reference, nextCurrent, [{type: "load_probe_candidate"}], null);
                await commit(preview);
            }
            if (bound && selector.value === entryConnector) {
                return {loaded: true, mode: "bound", rebound: true, warningPreserved: false};
            }
            if (selector.value === entryConnector) {
                const rebound = await rebindCurrent(entryConnector);
                return rebound
                    ? {loaded: true, mode: "bound", rebound: true, warningPreserved: false}
                    : {loaded: true, mode: "unbound", rebound: false, warningPreserved: true};
            }
            notify(`Switch back to ${entryConnector} and re-read before testing or installing.`, "warning");
            return {loaded: true, mode: "unbound", rebound: false, warningPreserved: true};
        }
        const name = (typeof entry?.label === "string" && entry.label.trim())
            ? `${entry.label.trim()}.bin`
            : "probe-candidate.bin";
        const opened = await replaceSource(() => load(null, () => post("/api/parse", {edid_hex: hex}), name));
        if (!opened) return false;
        return {loaded: true, mode: "offline", rebound: false, warningPreserved: false};
    }

    async function applyAndTestCandidate(steps, opts = {}) {
        if (sessionBusy() || reviewOpen || candidateTrialActive) {
            throw new Error("Finish the current action before testing a candidate.");
        }
        const {
            label = "",
            allowExperimental = false,
            targetMode = null,
            timeoutSeconds = 15,
            baselineHex = null,
        } = (opts && typeof opts === "object") ? opts : {};
        if (!Array.isArray(steps) || !steps.length) {
            return {state: "failed", signal_summary: null, trial_id: null, error: "No candidate edits were provided."};
        }
        const reference = snapshot();
        if (!reference) {
            return {state: "failed", signal_summary: null, trial_id: null, error: "Read a connected display first."};
        }
        if (!readyForDevice() || hasPending()) {
            return {
                state: "failed",
                signal_summary: null,
                trial_id: null,
                error: "Read and bind the connected display before testing candidates.",
            };
        }
        const connector = reference.origin.connector;
        const rawBaseline = typeof baselineHex === "string" ? baselineHex.trim().toLowerCase() : "";
        const startHex = rawBaseline || reference.original_hex;
        if (!/^(?:[0-9a-f]{256})+$/.test(startHex)) {
            return {
                state: "failed",
                signal_summary: null,
                trial_id: null,
                error: "Candidate baseline EDID is invalid.",
            };
        }
        candidateTrialActive = true;
        try {
            let data;
            let overallDiff;
            try {
                const response = await reviewPost(reference, "/api/modify", {
                    original_hex: reference.original_hex,
                    origin: reference.origin,
                    edid_hex: startHex,
                    modifications: structuredClone(steps),
                });
                data = checked(response, connector, original);
                overallDiff = startHex === reference.original_hex
                    ? data.diff
                    : await reviewPost(reference, "/api/diff", {
                        original_hex: reference.original_hex,
                        modified_hex: data.edid_hex,
                    });
                fresh(reference);
            } catch (error) {
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: error?.message || "Could not prepare candidate edits.",
                };
            }
            if (!readyForDevice() || hasPending()) {
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: "The display state changed before the trial could start.",
                };
            }
            const review = data.review;
            if (!review?.can_draft) {
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: (review?.draft_errors || []).join(" ") || "Candidate edits cannot be applied.",
                };
            }
            if (!review.changed || !overallDiff?.total_byte_changes) {
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: "Candidate edits leave the EDID unchanged.",
                };
            }
            const isExp = Boolean(review.can_experimental_activate && !review.can_activate && !review.replacement_id);
            if (!review.can_activate && !isExp) {
                const errs = review.hard_blocking_errors?.length
                    ? review.hard_blocking_errors
                    : review.activation_errors;
                return {
                    state: "failed",
                    signal_summary: null,
                    trial_id: null,
                    error: (errs || []).join(" ") || "Candidate edits cannot be tested on this display.",
                };
            }
            const payload = freeze({
                original_hex: reference.original_hex,
                origin: reference.origin,
                edid_hex: data.edid_hex,
                review_token: data.review_token,
            });
            const ephemeralSource = Object.freeze({
                key: reference.key,
                original_hex: reference.original_hex,
                origin: reference.origin,
                data,
                revision: reference.revision,
            });
            const trialResult = await trials.runCandidateTrial({
                connector,
                payload,
                data,
                edidHex: data.edid_hex,
                originalHex: reference.original_hex,
                edidSha256: data.review.sha256,
                review: data.review,
                diff: overallDiff,
                label: typeof label === "string" ? label : "",
                allowExperimental: Boolean(allowExperimental),
                targetMode: targetMode || null,
                timeoutSeconds,
                source: ephemeralSource,
            });
            if ((trialResult?.state === "reverted" || trialResult?.state === "kept") &&
                !bound && !loading &&
                original?.origin?.connector === connector &&
                selector.value === connector) {
                await rebindCurrent(connector);
            }
            return trialResult;
        } finally {
            candidateTrialActive = false;
        }
    }

    api.workspace = Object.freeze({
        snapshot, isBound, readyForDevice, readyReason,
        marksVersion: () => marksVersion,
        connectorLoadError: () => connectorLoadError,
        clearIdentity: connector => identities.delete(connector),
        rebindCurrent,
        openInstallReview,
        jumpToTarget,
        ui: workspaceUi,
        hasPending, hasEdits, prepare, preparePlan, showPreview, commit, delivery, request,
        prepareDefaults: file => prepareOverride("resolve_defaults", file),
        prepareExtensions: file => prepareOverride("copy_extensions", file), checkedRelinks,
        prepareReplacement: file => prepareOverride("replace_extensions", file),
        reviewCruFile: (reference, file, options) => run(() => reviewCruFile(reference, file, options)),
        reviewCruBlock: (reference, block) => run(() => reviewCruFile(reference, null, {block})),
        loadConnector, loadFile, readDocumentFile, replaceSource, verifiedBytes, exportFile, exportDraft, reset,
        notify, reportError, formatAppliedBeforeError, needsSudoContent, polkitReasonText, adminCli,
        copyButton: ui.copyButton,
        getConnectorIdentity,
        getCapabilities: () => capabilities,
        loadCapabilities,
        trialStatus: () => trials.status?.() || {busy: trials.busy(), unknown: false, active: false, active_connectors: [], kept_connectors: [], sync_error: ""},
        setMode, dialog: ui.dialog,
        displayDrafts: () => drafts.displays(revision),
        getConnectors: () => connectors.slice(), refreshConnectors, inspectSources, selectConnector, catalog,
        originalDocument: () => original?.document ?? null,
        comparison: ui.comparison, startTrial: trials.start,
        loadProbeCandidate, applyAndTestCandidate,
    });

    async function runQuickSourceAction(fn) {
        if (document.body.classList.contains("quick-fix-mode")) {
            api.recovery?.showStep1Error?.("");
        }
        try {
            return await fn();
        } catch (error) {
            if (document.body.classList.contains("quick-fix-mode") &&
                error?.name !== "StaleReview" &&
                error?.data?.code !== "polkit_cancelled") {
                api.recovery?.showStep1Error?.(error?.message || "This operation could not be completed.");
            }
            throw error;
        }
    }

    const action = (id, fn) => $(id)?.addEventListener("click", () => run(fn));
    ui.init();
    action("read-btn", async () => {
        const readBtn = $("read-btn");
        if (readBtn) readBtn.disabled = true;
        try {
            return await runQuickSourceAction(() => replaceSource(() => loadConnector(selector.value), {rebindConnector: selector.value}));
        } finally {
            updateControls();
        }
    });
    action("refresh-btn", () => runQuickSourceAction(() => refreshConnectors(true)));
    action("display-sources-btn", inspectSources);
    action("mod-preview-btn", reviewChanges);
    action("mod-reset-btn", reset);
    action("mod-export-btn", exportFile);
    action("save-original-btn", saveOriginal);
    action("review-file-btn", reviewDisplayFile);
    action("settings-btn", ui.settings);
    action("history-btn", () => ui.showHistory(snapshot()));
    action("drafts-btn", showDrafts);
    action("multi-display-btn", showDrafts);
    action("cancel-all-btn", cancelAll);
    $("more-probe-log-btn")?.addEventListener("click", () => window.EDIDWIZ?.probeLog?.open?.());
    $("more-diagnose-btn")?.addEventListener("click", () => {
        if (!current || loading) return;
        if (typeof window.EDIDWIZ?.openDiagnose === "function") {
            window.EDIDWIZ.openDiagnose();
        } else {
            window.EDIDWIZ?.diagnose?.open?.();
        }
        const moreMenu = $("header-more-menu");
        if (moreMenu?.open) moreMenu.open = false;
    });
    for (const id of ["header-file-menu", "header-more-menu"]) {
        const menu = $(id);
        if (!menu) continue;
        menu.addEventListener("toggle", () => {
            if (menu.open) closeHeaderMenus(menu);
        });
    }
    document.addEventListener("click", event => {
        const target = event.target;
        if (target?.closest?.('input[type="file"]')) return;
        for (const id of ["header-file-menu", "header-more-menu"]) {
            const menu = $(id);
            if (!menu?.open) continue;
            if (!menu.contains(target)) {
                menu.open = false;
            } else if (target?.closest?.("button") && !target?.closest?.("summary")) {
                menu.open = false;
            }
        }
    });
    document.addEventListener("keydown", event => {
        if (event.key === "Escape" && !document.querySelector("dialog[open]")) {
            let focusSummary = null;
            for (const id of ["header-file-menu", "header-more-menu"]) {
                const menu = $(id);
                if (!menu?.open) continue;
                if (menu.contains(document.activeElement)) {
                    focusSummary = menu.querySelector("summary");
                }
                menu.open = false;
            }
            focusSummary?.focus({preventScroll: true});
            return;
        }
        if (event.ctrlKey && !event.altKey && !event.shiftKey && !event.metaKey &&
            event.key.toLowerCase() === "z") {
            const target = event.target;
            if (target?.closest?.('input, textarea, select, [contenteditable], [contenteditable="true"]')) return;
            if (document.querySelector("dialog[open]") || reviewOpen || loading || preparingBatch) return;
            if (typeof ui.undoLast !== "function") return;
            const snap = snapshot();
            if (!snap) return;
            event.preventDefault();
            run(() => ui.undoLast(snap));
        }
    });
    window.addEventListener("beforeunload", event => {
        if (api.signal?.isStopped?.()) return;
        if (hasEdits() || drafts.size || (api.statusBar?.marked?.().length || 0) > 0 || Boolean(api.hasOrganizerCopies?.())) {
            event.preventDefault();
            event.returnValue = "";
        }
    });
    document.addEventListener("edid-removal-change", () => {
        marksVersion++;
        updateControls();
    });
    document.addEventListener("edid-guided-change", updateControls);
    document.addEventListener("edid-copy-change", updateControls);
    $("recover-file-btn")?.addEventListener("click", () => {
        if (!sessionBusy()) $("recover-file-input")?.click();
    });
    $("recover-file-input")?.addEventListener("change", event => {
        const file = event.target.files[0];
        event.target.value = "";
        if (file && !sessionBusy()) run(() => recoverFile(file));
    });
    $("file-label")?.addEventListener("click", () => {
        if (!fileBlocked()) $("file-input")?.click();
    });
    $("file-input")?.addEventListener("change", event => {
        const file = event.target.files[0];
        event.target.value = "";
        if (file && !fileBlocked()) run(() => runQuickSourceAction(() => replaceSource(() => loadFile(file))));
    });
    selector.addEventListener("change", () => {
        userSelectedConnector = true;
        selected();
    });
    for (const button of document.querySelectorAll("#mode-toggle [data-mode]")) {
        button.addEventListener("click", () => setMode(button.dataset.mode));
    }
    let mode;
    try { mode = localStorage.getItem(modeKey); } catch (_) { /* Quick fix by default. */ }
    setMode(mode);
    window.__edidRecorder?.init({notify, download: ui.download});
    let started = false;
    function startWorkspace() {
        if (started) return;
        started = true;
        trials.init();
        refresh();
        loadCapabilities();
        run(() => refreshConnectors(true));
    }
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", startWorkspace, {once: true});
    } else {
        startWorkspace();
    }
})();
