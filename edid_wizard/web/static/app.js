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
    const openEntryNotice = "Choose Add or Cancel in Expert → Fields before switching to Quick fix.";
    let original = null;
    let current = null;
    let previousFile = null;
    let key = null;
    let sourceName = "";
    let preparingBatch = false;
    let revision = 0;
    let bound = false;
    let loading = false;
    let connectors = [];
    let connectorStatuses = new Map();
    let identities = new Map();
    let userSelectedConnector = false;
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
                    exportNote = "Export a reviewed binary file first (edid-modified.bin), then preview it in a terminal:";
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

    function needsSudoContent(error, context = {}, {open = true} = {}) {
        const detail = error?.data || {};
        const reason = detail.polkit_reason ?? capabilities?.polkit_reason ?? "";
        const polkitDetail = detail.polkit_detail ?? capabilities?.polkit_detail ?? "";
        const box = ui.node("div", null, "guided-install-review");
        box.append(ui.node("p", polkitReasonText(reason, polkitDetail)));
        const {commands, exportNote} = needsSudoCommands(context);
        if (exportNote) box.append(ui.node("p", exportNote));
        if (commands.length) {
            const details = ui.node("details", null, "guided-command");
            details.open = Boolean(open);
            details.append(ui.node("summary", "Terminal command"));
            for (const cmd of commands) details.append(ui.node("code", cmd));
            box.append(details);
        }
        return box;
    }

    function loadCapabilities() {
        capabilitiesPromise ??= request("/api/capabilities").then(data => {
            if (data && typeof data === "object") {
                capabilities = freeze(data);
                announce("edid-capabilities-change");
            }
            return capabilities;
        }).catch(() => null);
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

    function reportError(error, context = {}) {
        if (error?.name === "StaleReview") return;
        const detail = error?.data;
        if (detail?.code === "polkit_cancelled") {
            notify(polkitCancelledMessage);
            return;
        }
        const message = error?.message || "This operation could not be completed.";
        notify(message, "error");
        if (detail?.committed === false && Array.isArray(detail.applied_before_error)) {
            const prior = detail.applied_before_error.map(name => name.replaceAll("_", " ")).join(", ");
            const text = prior ? `${message}\nEarlier steps discarded: ${prior}.` : message;
            ui.dialog({title: "Review failed", message: text, error: true}).catch(() => notify(text, "error"));
            return;
        }
        const hasErrors = Array.isArray(detail?.errors) && detail.errors.some(item => String(item ?? "").trim());
        if (!detail?.needs_sudo && !detail?.rollback_failed && !detail?.backup_path && !hasErrors) return;
        const content = ui.node("div", null, "guided-install-review");
        if (detail.needs_sudo) {
            content.append(needsSudoContent(error, context, {open: true}));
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
        const title = detail.rollback_failed ? "Recovery needs attention" :
            detail.needs_sudo ? "Administrator access required" : "Operation failed";
        ui.dialog({title, message, content, error: true}).catch(() => notify(message, "error"));
    }

    function run(fn, context = {}) {
        Promise.resolve().then(fn).catch(error => reportError(error, context));
    }

    async function exchange(path, options = {}, binary = false) {
        const url = new URL(path, location.origin);
        if (url.origin !== location.origin || !url.pathname.startsWith("/api/") || url.username || url.password ||
            url.hash || url.searchParams.has("token")) throw new Error("Invalid local API path.");
        const method = (options.method || "GET").toUpperCase();
        if (!["GET", "POST"].includes(method)) throw new Error("Unsupported request method.");
        const headers = new Headers(options.headers);
        if (method === "POST") {
            const csrf = document.querySelector('meta[name="csrf-token"]')?.content;
            if (!csrf) throw new Error(
                "The EDID Wizard session is incomplete. Reload this page; if that fails, click Stop server in any open EDID Wizard tab before re-launching."
            );
            headers.set("X-CSRF-Token", csrf);
            if (options.body instanceof FormData) headers.delete("Content-Type");
            else if (options.body != null) headers.set("Content-Type", "application/json");
        }
        let response;
        try {
            response = await fetch(url, {...options, method, headers, redirect: "error",
                credentials: "same-origin", mode: "same-origin", cache: "no-store", referrerPolicy: "same-origin"});
        } catch (error) {
            if (error?.name === "AbortError") throw error;
            throw failure(
                "The EDID Wizard server did not respond (it may have stopped). Check the current state before trying again. To restart, click Stop server in any open EDID Wizard tab if still reachable, then re-launch EDID Wizard.",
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
        if (!response.ok || !data || typeof data !== "object") {
            const fallback = response.status === 401
                ? "EDID Wizard session expired. Click Stop server in any existing EDID Wizard tab before re-launching from your application menu (a new launch starts a fresh session without this tab's drafts or trial history), or open the current launch link from your terminal."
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

    function hasPending() {
        return !!current && forms.hasPending();
    }

    function hasEdits() {
        return !!current && (!sameCopy(current, original) || hasPending());
    }

    function readyReason() {
        if (!current) return "no_source";
        if (loading) return "loading";
        if (!original?.origin?.connector) return "offline";
        if (!bound || selector.value !== original.origin.connector) return "unbound";
        if (api.statusBar?.isMarked(selector.value)) return "marked";
        if (trials.isUnknown?.()) return "trial_unknown";
        if (trials.isActive?.()) return "trial_active";
        if (trials.isActing?.()) return "trial_action";
        return "";
    }

    function readyForDevice() {
        return !!(current && bound && !loading && original.origin.connector &&
            selector.value === original.origin.connector && !api.statusBar?.isMarked(selector.value) && !trials.busy());
    }

    function updateControls() {
        $("read-btn").disabled = !selector.value;
        $("display-sources-btn").disabled = !selector.value || loading;
        $("mod-actions").hidden = !current;
        $("mod-actions-expert").hidden = !current;
        $("history-btn").disabled = !current;
        const draftButton = $("drafts-btn");
        const marked = api.statusBar?.marked().length || 0;
        draftButton.textContent = "Drafts (" + drafts.size + ")" + (marked ? " · " + marked + " marked" : "");
        draftButton.disabled = !(drafts.size || marked) || loading || preparingBatch;
        const cancel = $("cancel-all-btn");
        cancel.hidden = !(marked || drafts.size || hasPending() || ui.hasHistory() || api.hasOrganizerCopies?.());
        cancel.disabled = cancel.hidden || sessionBusy();
        $("workspace-dirty").hidden = !hasPending();
        if (warning.textContent === openEntryNotice && !forms.hasOpenEntry()) {
            warning.textContent = warning.title = "";
        }
        $("save-original-btn").hidden = !current || loading;
        $("review-file-btn").hidden = !readyForDevice();
        $("workspace-source").textContent = !current ? "" : !original.origin.connector ? "Offline file · " + sourceName :
            readyForDevice() ? original.origin.connector : `${original.origin.connector} · offline`;
        $("mod-reset-btn").disabled = !hasEdits();
        const trialBlock = trials.isUnknown?.() ? "Trial status could not be checked. Use Recheck trials in the bottom bar." :
            trials.isActive?.() ? "A display trial is active. Open Display trial active in the bottom bar." :
            trials.isActing?.() ? "Wait for the current display trial action to finish." : "";
        const reason = !current ? "" : api.statusBar?.isMarked(original.origin.connector) ?
            "Undo the removal mark in Drafts before testing this display." :
            trialBlock ? trialBlock :
            !readyForDevice() ? "Read the intended connector before a display trial." :
            hasPending() ? "Review and apply pending edits first." :
                !current.review.changed ? "Make a change before starting a trial." :
                    !current.review.can_activate ? current.review.activation_errors.join(" ") : "";
        $("mod-write-btn").disabled = !current || !!reason || trials.busy();
        $("mod-write-reason").textContent = reason;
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
        ui.display(state, loading);
        forms.populate(state, ui.collapsed());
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
        if (loading || original?.origin.connector) {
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

    function statusSortRank(status) {
        if (status === "connected") return 0;
        if (status === "unreadable") return 1;
        if (status === "unknown") return 2;
        if (status === "disconnected") return 3;
        return 2;
    }

    function identifiedDisplays(result) {
        const labels = new Map();
        const invalid = new Error("The display inventory is incomplete. Identify the displays again.");
        const valid = api.statusBar.validConnector;
        if (!Array.isArray(result.connected_displays) || !result.read_errors ||
            typeof result.read_errors !== "object" || Array.isArray(result.read_errors)) throw invalid;
        const statusesObj = result.statuses && typeof result.statuses === "object" && !Array.isArray(result.statuses)
            ? result.statuses : null;
        const errStatusesObj = result.read_error_statuses && typeof result.read_error_statuses === "object" &&
            !Array.isArray(result.read_error_statuses) ? result.read_error_statuses : null;
        for (const display of result.connected_displays) {
            if (!valid(display?.connector) || labels.has(display.connector) || !validDigest(display.edid_sha256) ||
                typeof display.monitor_name !== "string" || typeof display.display_id !== "string") throw invalid;
            const st = validConnectorStatus(display.status) ? display.status : "connected";
            const label = [display.connector, display.display_id, display.monitor_name, st].filter(Boolean).join(" · ");
            labels.set(display.connector, {label, digest: display.edid_sha256, status: st, rank: 0, edidError: ""});
        }
        // An unreadable EDID might be a permission error, an empty property or a disconnected port.
        for (const [name, entry] of Object.entries(result.read_errors)) {
            if (!valid(name) || labels.has(name)) throw invalid;
            const entryStatus = entry && typeof entry === "object" ? entry.status : null;
            const rawStatus = validConnectorStatus(entryStatus) ? entryStatus :
                validConnectorStatus(statusesObj?.[name]) ? statusesObj[name] :
                validConnectorStatus(errStatusesObj?.[name]) ? errStatusesObj[name] : null;
            const edidError = typeof entry === "string" ? entry :
                (entry && typeof entry === "object" && typeof (entry.edid_error || entry.error) === "string"
                    ? (entry.edid_error || entry.error) : "");
            let label = name + " · EDID unavailable";
            if (rawStatus === "connected") label = name + " · connected · EDID unavailable";
            else if (rawStatus === "unreadable") label = name + " · unreadable · EDID unavailable";
            else if (rawStatus === "unknown") label = name + " · status unknown · EDID unavailable";
            else if (rawStatus === "disconnected") label = name + " · disconnected · EDID unavailable";
            const rank = rawStatus ? (rawStatus === "connected" ? 1 : statusSortRank(rawStatus) + 1) : 2;
            labels.set(name, {label, status: rawStatus || "unknown", rank, edidError});
        }
        if (labels.size !== result.connector_count) throw invalid;
        return labels;
    }

    async function refreshConnectors(identify = false) {
        const order = ++listing;
        const result = await request(identify ? "/api/status" : "/api/connectors");
        if (order !== listing) return connectors.slice();
        const displays = identify ? identifiedDisplays(result) : new Map();
        const names = identify ? [...displays.keys()] : result.connectors;
        if (!Array.isArray(names) || !names.every(name => typeof name === "string")) {
            throw new Error("The connector inventory is unavailable.");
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
        const connectedSet = !identify && Array.isArray(result.connected)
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
        } else if (connectedSet.size > 0) {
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
            const label = connectedSet.size > 0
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
        if (shouldAutoSelect) {
            selector.value = result.connected_displays[0].connector;
            if (selector.value !== previous) {
                notify(`Selected connected display ${selector.value}.`);
            }
        } else if (connectors.includes(previous)) {
            selector.value = previous;
        }
        selector.disabled = !connectors.length;
        if (previous && previous !== selector.value && (loading || original?.origin.connector)) selected();
        else if (identify && bound && displays.get(previous)?.digest !== original.origin.original_sha256) {
            invalidate();
            notify("The display changed or could not be identified. Read it again before applying an override.", "warning");
        }
        updateControls();
        announce("edid-connectors-change");
        return connectors.slice();
    }

    const validDigest = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);

    async function inspectSources() {
        const connector = selector.value;
        if (!api.statusBar.validConnector(connector) || loading) throw new Error("Select an available display first.");
        const order = revision;
        const inventory = listing;
        const currentSource = () => connector === selector.value && order === revision &&
            inventory === listing && !loading;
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
        const item = (label, message, digest) => {
            content.append(ui.node("strong", label), ui.node("p", message));
            if (validDigest(digest)) content.append(ui.node("p", "SHA-256 " + digest, "workspace-digest"));
        };
        const live = saved.effective_hex ? (await hashEdid(saved.effective_hex)).digest : null;
        const changed = !slot.error && !saved.error && live !== slot.edid_sha256;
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
        item("Current DRM EDID", state, changed ? null : slot.edid_sha256 || live);
        const slotErrorNote = slot.error && (slot.data?.needs_sudo || slot.status === 403)
            ? `${slot.error} Read-only status checks do not trigger a Polkit prompt unless elevated.`
            : slot.error;
        item("Temporary override", slot.error ? "Unavailable. " + slotErrorNote :
            !slot.override_sha256 ? "No override in the slot." :
            changed || slot.activation_issue || slot.active === null ? "Staged · activation unverified" :
            slot.active ? "Matches the current DRM EDID. Check the picture separately." : "Staged · inactive",
            slot.override_sha256);
        if (slot.activation_issue) content.append(ui.node("p", slot.activation_issue));
        // A drifted installation can still have a readable file. Its bytes differ from the record.
        const stored = saved.persisted_hex ? await hashEdid(saved.persisted_hex).catch(() => null) : null;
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
                    pendingReboot ? " · pending next reboot (not active yet)" : " · activation unverified"),
            stored?.digest);
        if (drift) item("Installation record", "Expected digest when the installation was saved.", saved.installation_sha256);
        if (!issues && validDigest(saved.pre_install_sha256)) {
            item("Before installation", "Open this backup offline from Installations. It may already contain an override.",
                saved.pre_install_sha256);
        }
        const cli = adminCli();
        if (slot.error && (slot.data?.needs_sudo || slot.status === 403 || slotConnected === true)) {
            const details = ui.node("details", null, "guided-command");
            details.open = true;
            details.append(ui.node("summary", "Inspect this display in an administrator terminal"));
            details.append(ui.node("code", `sudo ${cli} override-status ${connector}`));
            if (slotConnected === true) {
                details.append(ui.node("code", `sudo ${cli} reprobe ${connector} --dry-run`));
            }
            details.append(ui.node("p", "These read-only/preview commands leave the display unchanged."));
            content.append(details);
        } else if (!slot.error && !changed && slot.connected) {
            const details = ui.node("details", null, "guided-command");
            details.append(ui.node("summary", "Preview a display scan or temporary override change in a terminal"));
            const preview = (command, option = "") => details.append(ui.node("code",
                "sudo " + cli + " " + command + " " + connector + option + " --dry-run"));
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
        loading = false;
        if (previousFile) {
            ({original, current} = previousFile);
            previousFile = null;
        } else leaveSource();
        refresh();
    }

    async function load(connector, action, name, expected = null) {
        const identified = identities.get(connector);
        const order = ++revision;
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

    async function replaceSource(action) {
        // A newer read advances the revision even while both snapshots are empty.
        const order = revision;
        const check = () => {
            if (order !== revision) throw stale();
        };
        if (hasEdits()) {
            const choice = await ui.dialog({
                title: "Switch source?",
                message: "Reviewed edits stay in Drafts until this tab is closed or reloaded." +
                    (hasPending() ? " Switching discards pending fields." : ""),
                actions: [{label: "Cancel", value: null},
                    {label: hasPending() ? "Discard pending fields" : "Continue", id: "replace-document",
                        value: "replace", danger: hasPending()}],
            });
            if (choice !== "replace" || order !== revision) return;
        }
        try {
            return await action(check);
        } catch (error) {
            if (error?.name !== "StaleReview") throw error;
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
        invalidate();
        const order = revision;
        const check = () => {
            if (revision !== order || loading || hasPending() || trials.busy()) throw stale();
            if (selection.some(d => !connectors.includes(d.original.origin.connector))) {
                throw new Error("A selected display is unavailable. Refresh the list and try again.");
            }
        };
        preparingBatch = true;
        updateControls();
        notify("Checking the selected displays against their originals…");
        try {
            const snapshots = await drafts.prepareBatch(selection, order, check, removals);
            check();
            notify(removals.length ? "Selected displays verified. Review startup changes before saving." :
                "Selected displays verified. Review the proposed edits before testing them.");
            await api.batch.review(snapshots, removals);
        } finally {
            preparingBatch = false;
            updateControls();
        }
    }

    function sessionBusy() {
        return loading || preparingBatch || trials.busy() || api.recovery?.busy();
    }

    async function cancelAll() {
        if (sessionBusy() || reviewOpen) throw new Error("Finish the current action before cancelling this tab’s edits.");
        const order = revision;
        const marked = api.statusBar.marked();
        const content = ui.node("div");
        const changes = ["all edit history", "copied timings, resolution sets and extension blocks"];
        if (drafts.size) changes.push(drafts.size === 1 ? "1 draft" : drafts.size + " drafts");
        if (hasPending()) changes.push("pending fields");
        if (marked.length) changes.push(marked.length === 1 ? "1 removal mark" : marked.length + " removal marks");
        content.append(ui.node("p", "This clears " + new Intl.ListFormat("en").format(changes) + " from this tab."));
        if (marked.length) content.append(ui.node("p", "Installations kept · " + marked.map(r => r.connector).join(", ")));
        if (current) content.append(ui.node("p", "The open editor will return to its original bytes."));
        const answer = await ui.dialog({
            title: "Cancel all edits in this tab?", content,
            message: "This cannot be undone. Files, displays, saved installations and trials stay unchanged.",
            actions: [{label: "Keep editing", value: null},
                {label: "Discard all edits and marks", id: "confirm-cancel-all", value: "discard", danger: true}],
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
            if (hasPending()) throw new Error("Apply or reset pending fields before switching drafts.");
        };
        check();
        const choice = await drafts.choose(key, connectors, trials.busy());
        if (!choice) return;
        check();
        const {action, draft, selection} = choice;
        if (action === "unmark") {
            if (!api.statusBar.mark(draft.connector, draft.installation_id, false)) throw stale();
            notify("Removal mark cleared for " + draft.connector + ". Draft edits are unchanged.");
            return;
        }
        if (action === "remove") {
            if (sessionBusy()) throw new Error("Finish the current action before reviewing removals.");
            return api.recovery.reviewMarked(choice.removals);
        }
        if (action === "review") {
            if (trials.isUnknown?.()) throw new Error("Recheck trials in the bottom bar before reviewing other displays.");
            if (trials.busy()) throw new Error("Check the current trial before reviewing other displays.");
            return reviewSelection(selection, choice.removals);
        }
        if (action === "resume") return loadConnector(draft.original.origin.connector, draft);
        if (action === "discard") {
            const answer = await ui.dialog({title: "Discard this draft?",
                message: `Remove the reviewed edits and history for ${draft.name} from this tab. The display is unchanged.`,
                actions: [{label: "Cancel", value: null}, {label: "Discard draft", value: "discard", danger: true}]});
            if (answer !== "discard") return;
            check();
            drafts.discard(draft.key);
            if (key === draft.key) current = original;
            revision++;
            refresh();
            notify("Draft and its history removed from this tab.");
        } else if (action === "offline") {
            leaveSource();
            key = draft.key;
            sourceName = draft.name;
            original = draft.original;
            current = draft.data;
            revision++;
            refresh();
            notify(current.review.changed ?
                "Draft open offline. Export to keep a file or read the display to verify it." :
                Object.keys(current.excludedProperties || {}).length ?
                    "Draft open offline. Excluded property values stay in this tab." :
                    "Draft open offline. Only the original blocks used for Reset differ. These stay in this tab.");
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
            sameProperties(reference.data, data) ? "Only the original blocks used for Reset will change." :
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

    async function prepare(operations = [], pastedChoices = null) {
        const reference = snapshot();
        if (!reference) throw new Error("Read a display or open a file first.");
        if (!Array.isArray(operations)) throw new Error("Edit operations must be an ordered list.");
        const pending = forms.collect();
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
        return reviewed(reference, data, steps, JSON.stringify(pending));
    }

    async function preparePlan(plan) {
        const reference = snapshot();
        if (!reference) throw new Error("Read a display or open a file first.");
        if (hasPending()) throw new Error("Apply or reset the pending fields before opening a plan.");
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
        if (hasPending()) throw new Error("Apply or reset pending fields before importing a file.");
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
        if (preview.pending !== null && JSON.stringify(forms.collect()) !== preview.pending) throw stale();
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

    async function reviewAndApply(operations = []) {
        if (reviewOpen) return;
        reviewOpen = true;
        try {
            const preview = await prepare(operations);
            if (await showPreview(preview)) await commit(preview);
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
        if (hasPending()) throw new Error("Review and apply pending edits before changing the display.");
        const active = reference.data;
        if (!active.review.changed) throw new Error("No changes are ready to apply.");
        const eligible = review => review.can_activate ||
            Boolean(replacementId && review.replacement_id === replacementId);
        if (!eligible(active.review)) throw new Error(active.review.activation_errors.join(" "));
        // A previous device request might have consumed the review. Never retry a mutation.
        const data = await reviewReference(reference, active, []);
        if (!readyForDevice() || hasPending() || data.edid_hex !== active.edid_hex ||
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

    function reviewSpeakerRepairs(report, source, content) {
        if (report.checksums.length) throw new Error("Recover only one kind of file damage at a time.");
        content.append(ui.node("p", "CRU keeps the first 20 speaker bits. This discards the following data " +
            "from oversized allocations and repacks their blocks. Keep the original file.", "workspace-warning"));
        const seen = new Set();
        for (const {block, before, records} of report.speaker_repairs) {
            const start = block * 128;
            if (!Number.isInteger(block) || block < 1 || start + 128 > source.length || seen.has(block) ||
                !/^(02|70)[0-9a-f]{254}$/.test(before) || !records.length)
                throw new Error("The speaker repair blocks do not match the file.");
            seen.add(block);
            const original = Uint8Array.from(before.match(/../g), pair => Number.parseInt(pair, 16));
            const after = report.draft_hex.slice(start * 2, start * 2 + 256);
            if (original[0] !== source[start] || before === after || (original.reduce((a,b) => a+b,0) & 255))
                throw new Error("The speaker repair requires a block with a valid original checksum.");
            source.set(original, start);
            for (const {offset, discarded, cleared_mask} of records) {
                const header = source[offset];
                const end = offset + 1 + (header & 31);
                if (!Number.isInteger(offset) || offset < start + 4 || end > start + 127 ||
                    (header >> 5) !== 4 || (header & 31) <= 3 || (source[offset + 3] & 240) !== cleared_mask ||
                    before.slice((offset - start + 4) * 2, (end - start) * 2).match(/../g).join(" ") !== discarded)
                    throw new Error("Discarded speaker bytes do not match the original record.");
                content.append(ui.node("p", "Block " + block + " · byte " + offset + " · Discard hex " +
                    discarded.toUpperCase() + " · Clear byte 3 mask 0x" + cleared_mask.toString(16).padStart(2,"0").toUpperCase()));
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
            const [item] = checksums, end = draft.length - 1;
            if (checksums.length !== 1 || !item || item.stored !== null || copies !== 1 ||
                    item.offset !== end || item.block * 128 + 127 !== end || item.computed !== draft[end] ||
                    (draft.slice(-128).reduce((a,b)=>a+b,0) & 255))
                throw new Error("The missing checksum does not match the final extension.");
            content.append(ui.node("p", "Missing final checksum · block " + item.block + " · byte " + end +
                " · Append " + item.computed + ". All earlier bytes stay unchanged."));
            return draft.subarray(0, end);
        }
        const names = new Map([
            ["duplicate-base", "Matching base blocks"],
            ["repeated-inf", "Repeated monitor INF copies"],
            ["repeated-slot", "Matching EDID slots in the installer"],
        ]);
        if (!names.has(kind) || !Number.isInteger(copies) || copies < 2 || checksums.length)
            throw new Error("The file does not identify one unambiguous copy.");
        content.append(ui.node("p", names.get(kind) + " · " + copies + " found. " +
            "Download one complete " + draft.length + "-byte EDID as a separate file."));
        if (kind === "duplicate-base")
            content.append(ui.node("p", "Only the complete base is retained. A second base is not an extension."));
        if (kind === "repeated-slot")
            content.append(ui.node("p", "Only the EDID data was read. The installer was never run."));
        return draft;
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
            report.draft_hex.slice(0, 252) !== reference.data.edid_hex.slice(0, 252) ||
            data.length !== before.length + Number(add) || copied !== incoming)
            throw new Error("The draft does not contain the requested block in the reviewed layout.");
        content.append(ui.node("p", (add ? "Insert a new block" : "Replace block " + index) +
            " with all 128 bytes of " + block.label + ". Check the extension order, counts and timing links.",
            "workspace-message"));
        if (incoming.startsWith("10")) {
            if (incoming.slice(8, 10) !== "00" && reference.data.document.base.standard_timings.length < 8)
                content.append(ui.node("p", "This draft has VTB standard timings. Fill all eight base standard " +
                    "timing slots before checked export or display use.", "workspace-warning"));
        } else content.append(ui.node("p", "This includes any HDMI physical address and display identifiers in " +
            "that block. They may belong to a different input or display.", "workspace-warning"));
    }

    function reviewDraftSlots(reference, report, draft, content, indexed) {
        const {copied_blocks: copied, default_extensions: defaults, declared_count: count, complete} = report;
        // Only a visible HF-EEODB in the first CTA can carry the count instead of byte 126.
        const hdmi = draft[128] === 2 && draft[129] >= 3 && draft[130] >= 7 && draft[130] <= 127 &&
            draft[132] === 0xe2 && draft[133] === 0x78;
        if (count > 7 || !coversExtensions(count, copied, defaults) ||
            complete !== (defaults.length === 0) || Boolean(report.diff) !== complete ||
            (indexed && report.draft_hex.slice(0, 252) !== reference.data.edid_hex.slice(0, 252)) ||
            draft[126] !== (hdmi ? 1 : count) || (hdmi && draft[134] !== count) ||
            draft.length !== ((copied.at(-1) ?? 0) + 1) * 128)
            throw new Error("The draft does not match the working base and declared extension positions.");
        for (let i = 0; i < draft.length / 128; i++) {
            const block = draft.subarray(i * 128, (i + 1) * 128);
            if ((block.reduce((a, b) => a + b, 0) & 255) || (i && block.some(Boolean) !== copied.includes(i)))
                throw new Error("The draft has unexpected bytes or a bad checksum in block " + i + ".");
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
            if (hasPending() || (clip && !clip.current())) throw stale();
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
            if ("model_profile" in report) {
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
            content.append(ui.node("p", "Working EDID SHA-256 " + report.target_sha256, "workspace-digest"),
                ui.node("p", file.name + " · SHA-256 " + report.input_sha256, "workspace-digest"));
            if (!slots && report.donor_sha256 !== report.input_sha256)
                content.append(ui.node("p", "Decoded EDID SHA-256 " + report.donor_sha256, "workspace-digest"));
            content.append(ui.node("p", "Draft SHA-256 " + report.draft_sha256, "workspace-digest"));
            if (!slots || report.complete) content.append(ui.comparison(null, report.diff));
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
            content.append(ui.node("p", file.name + " · " + file.size + " input bytes"),
                ui.node("p", "Input SHA-256 " + report.input_sha256, "workspace-digest"));
            for (const issue of report.issues) content.append(ui.node("p", issue, "workspace-warning"));
            let draft;
            if (report.can_repair) {
                draft = await verifiedBytes(report.draft_hex, report.draft_sha256);
                const source = report.kind ? reviewRecoveredCopy(report, draft, file.size, content) : draft.slice();
                if (!report.kind) {
                    if (report.speaker_repairs?.length) reviewSpeakerRepairs(report, source, content);
                    for (const {block, offset, stored, computed} of report.checksums) {
                        if (offset !== block * 128 + 127 || draft[offset] !== computed)
                            throw new Error("The checksum locations do not match the draft.");
                        source[offset] = stored;
                        content.append(ui.node("p", "Block " + block + " · byte " + offset + " · " + stored + " → " + computed));
                    }
                }
                if (await digestOf(source) !== report.decoded_sha256)
                    throw new Error("The draft changed data outside the reviewed repairs.");
                content.append(ui.node("p", "Draft SHA-256 " + report.draft_sha256, "workspace-digest"),
                    ui.node("p", "A valid checksum cannot establish that the data is intact. " +
                        "Compare this offline draft with a fresh read before using it.", "workspace-warning"));
            } else {
                content.append(ui.node("p", report.issues.length ?
                    "No available repair produces a complete draft." : "No checksum corrections are needed."));
            }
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
        content.append(ui.node("p", `${bytes.length} bytes · SHA-256 ${digest}`, "workspace-digest"));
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
        notify((profile ? "Profile candidate" : "Original EDID") + " download requested. Your edits are unchanged.");
    }

    async function exportFile() {
        const preview = await prepare();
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
            const defaults = options.format === "cru-bin" ? options.template_extensions || options.default_extensions : [];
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
            if (bytes.length !== size || bytes.some((value, i) => defaults.includes(Math.floor(i / 128)) ?
                value !== 0 : value !== expected[i])) {
                throw new Error("The download did not match the reviewed EDID.");
            }
        }
        verifyPreview(preview);
        const prefix = options.template_extensions ? "edid-cru-template-draft" :
            options.default_extensions ? "edid-cru-defaults" :
            options.draft ? "edid-draft" : "edid-modified";
        ui.download(blob, `${prefix}.${binary ? "bin" : options.format}`);
        notify("Download requested. Browser edits have not changed.");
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
        if (hasPending()) throw new Error("Apply or reset pending edits before restoring history.");
        const data = await reviewReference(reference, entry, []);
        if (data.edid_hex !== entry.edid_hex) throw stale();
        const preview = await reviewed(reference, data, [{type: "restore_history"}], null);
        if (await showPreview(preview)) await commit(preview);
    }

    function setMode(mode) {
        const expert = mode === "expert";
        if (!expert && forms.hasOpenEntry()) {
            notify(openEntryNotice, "warning");
            document.querySelector("#mod-panels .mod-sub-form:not([hidden])")?.scrollIntoView({block: "nearest"});
            return false;
        }
        document.body.classList.toggle("expert-mode", expert);
        document.body.classList.toggle("quick-fix-mode", !expert);
        for (const button of document.querySelectorAll("#mode-toggle [data-mode]")) {
            const active = (button.dataset.mode === "expert") === expert;
            button.classList.toggle("selected", active);
            button.setAttribute("aria-pressed", String(active));
        }
        try { localStorage.setItem(modeKey, expert ? "expert" : "quick"); } catch (_) { /* Session-only mode. */ }
        announce("edid-mode-change");
        return true;
    }

    const ui = api.createWorkspaceUI({
        run, notify, recall, toggleSections: value => forms.collapse(value), historyChanged: updateControls,
    });
    const drafts = api.createWorkspaceDrafts({ui, post, checked, checkedEdit, sameCopy});
    const forms = api.createWorkspaceFields({run, notify, edited, reviewAndApply, ui, catalog});
    const trials = api.createWorkspaceTrials({run, notify, snapshot, fresh, reviewDelivery, post, request, ui,
        readyForDevice, hasPending, invalidate, updateControls});

    api.workspace = Object.freeze({
        snapshot, readyForDevice, readyReason, hasPending, hasEdits, prepare, preparePlan, showPreview, commit, delivery, request,
        prepareDefaults: file => prepareOverride("resolve_defaults", file),
        prepareExtensions: file => prepareOverride("copy_extensions", file), checkedRelinks,
        prepareReplacement: file => prepareOverride("replace_extensions", file),
        reviewCruFile: (reference, file, options) => run(() => reviewCruFile(reference, file, options)),
        reviewCruBlock: (reference, block) => run(() => reviewCruFile(reference, null, {block})),
        loadConnector, loadFile, readDocumentFile, replaceSource, verifiedBytes, exportFile, reset,
        notify, reportError, needsSudoContent, polkitReasonText, adminCli,
        getCapabilities: () => capabilities,
        trialStatus: () => trials.status?.() || {busy: trials.busy(), unknown: false, active: false, active_connectors: [], kept_connectors: [], sync_error: ""},
        setMode, dialog: ui.dialog,
        displayDrafts: () => drafts.displays(revision),
        getConnectors: () => connectors.slice(), refreshConnectors, inspectSources, selectConnector, catalog,
        originalDocument: () => original?.document ?? null,
        comparison: ui.comparison, startTrial: trials.start,
    });

    const action = (id, fn) => $(id).addEventListener("click", () => run(fn));
    ui.init();
    forms.init();
    trials.init();
    action("read-btn", () => replaceSource(() => loadConnector(selector.value)));
    action("refresh-btn", () => refreshConnectors(true));
    action("display-sources-btn", inspectSources);
    action("mod-preview-btn", reviewAndApply);
    action("mod-apply-btn", reviewAndApply);
    action("mod-reset-btn", reset);
    action("mod-export-btn", exportFile);
    action("save-original-btn", saveOriginal);
    action("review-file-btn", reviewDisplayFile);
    action("settings-btn", ui.settings);
    action("history-btn", () => ui.showHistory(snapshot()));
    action("drafts-btn", showDrafts);
    action("cancel-all-btn", cancelAll);
    document.addEventListener("edid-removal-change", () => {
        if (!loading) revision++;
        updateControls();
    });
    document.addEventListener("edid-guided-change", updateControls);
    document.addEventListener("edid-copy-change", updateControls);
    $("recover-file-btn").addEventListener("click", () => $("recover-file-input").click());
    $("recover-file-input").addEventListener("change", event => {
        const file = event.target.files[0];
        event.target.value = "";
        if (file) run(() => recoverFile(file));
    });
    $("file-label").addEventListener("click", () => $("file-input").click());
    $("file-input").addEventListener("change", event => {
        const file = event.target.files[0];
        event.target.value = "";
        if (file) run(() => replaceSource(() => loadFile(file)));
    });
    selector.addEventListener("change", () => {
        userSelectedConnector = true;
        selected();
    });
    for (const button of document.querySelectorAll("#mode-toggle [data-mode]")) {
        button.addEventListener("click", () => setMode(button.dataset.mode));
    }
    $("expert-back-quick-btn").addEventListener("click", () => setMode("quick"));
    let mode;
    try { mode = localStorage.getItem(modeKey); } catch (_) { /* Quick fix by default. */ }
    setMode(mode);
    refresh();
    window.__edidRecorder?.init({notify, download: ui.download});
    loadCapabilities();
    run(refreshConnectors);
})();
