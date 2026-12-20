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
    let key = null;
    let sourceName = "";
    let preparingBatch = false;
    let revision = 0;
    let bound = false;
    let loading = false;
    let connectors = [];
    let listing = 0;
    let reviewOpen = false;
    let catalogPromise;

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

    function run(fn) {
        Promise.resolve().then(fn).catch(error => {
            if (error?.name === "StaleReview") return;
            const detail = error?.data;
            const message = error?.message || "This operation could not be completed.";
            notify(message, "error");
            if (detail?.committed === false && Array.isArray(detail.applied_before_error)) {
                const prior = detail.applied_before_error.map(name => name.replaceAll("_", " ")).join(", ");
                const text = prior ? `${message}\nEarlier steps discarded: ${prior}.` : message;
                ui.dialog({title: "Review failed", message: text, error: true}).catch(() => notify(text, "error"));
                return;
            }
            if (!detail?.needs_sudo && !detail?.rollback_failed && !detail?.backup_path) return;
            const backup = detail.backup_path ? `\nRecovery backup: ${detail.backup_path}` : "";
            const action = detail.needs_sudo
                ? "The browser cannot gain privileges. Export a reviewed file first. Use a privileged local command only after checking the target and file."
                : "Check the reported display state before attempting another change.";
            const text = `${message}\n${action}${backup}`;
            ui.dialog({title: detail.rollback_failed ? "Recovery needs attention" : "Display change unavailable",
                message: text, error: true}).catch(() => notify(text, "error"));
        });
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
            if (!csrf) throw new Error("The session is incomplete. Open the editor again.");
            headers.set("X-CSRF-Token", csrf);
            if (options.body instanceof FormData) headers.delete("Content-Type");
            else if (options.body != null) headers.set("Content-Type", "application/json");
        }
        let response;
        try {
            response = await fetch(url, {...options, method, headers, redirect: "error",
                credentials: "same-origin", mode: "same-origin", cache: "no-store", referrerPolicy: "no-referrer"});
        } catch (error) {
            if (error?.name === "AbortError") throw error;
            throw failure("The local server did not respond. Check the current state before trying again.", null, 0);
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
            const fallback = response.status === 401 ? "Session expired. Open the new private launch link." :
                response.status === 403 ? "Access denied. Verify the local session and permissions." :
                    "Incomplete response from the local editor.";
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

    function checked(data, connector, source = null) {
        if (!data?.document?.base || !data.review || !data.parsed?.base || !data.review_token ||
            !Array.isArray(data.document.extensions) || data.document.extensions.length + 1 !== data.size_bytes / 128 ||
            data.document.extensions.some((ext, i) => ext?.index !== i + 1) ||
            !data.origin?.token || data.origin.connector !== connector ||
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

    function checkedEdit(response, source, input) {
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
        return freeze({...data, blockOrigins});
    }

    function sameCopy(a, b) {
        // Equal EDID bytes can still have different Reset targets after a move.
        return a.edid_hex === b.edid_hex && a.blockOrigins.every((index, i) => index === b.blockOrigins[i]);
    }

    function hasPending() {
        return !!current && forms.hasPending();
    }

    function hasEdits() {
        return !!current && (!sameCopy(current, original) || hasPending());
    }

    function readyForDevice() {
        return !!(current && bound && !loading && original.origin.connector &&
            selector.value === original.origin.connector && !trials.busy());
    }

    function updateControls() {
        $("read-btn").disabled = !selector.value;
        $("mod-actions").hidden = !current;
        $("mod-actions-expert").hidden = !current;
        $("history-btn").disabled = !current;
        const draftButton = $("drafts-btn");
        draftButton.textContent = "Drafts (" + drafts.size + ")";
        draftButton.disabled = !drafts.size || loading || preparingBatch;
        $("workspace-dirty").hidden = !hasPending();
        if (warning.textContent === openEntryNotice && !forms.hasOpenEntry()) {
            warning.textContent = warning.title = "";
        }
        $("save-original-btn").hidden = !current || loading;
        $("review-file-btn").hidden = !readyForDevice();
        $("workspace-source").textContent = !current ? "" : !original.origin.connector ? "Offline file · " + sourceName :
            readyForDevice() ? original.origin.connector : `${original.origin.connector} · offline`;
        $("mod-reset-btn").disabled = !hasEdits();
        const reason = !current ? "" : !readyForDevice() ? "Read the intended connector before a display trial." :
            hasPending() ? "Review and apply pending edits first." :
                !current.review.changed ? "Make a change before starting a trial." :
                    !current.review.can_activate ? current.review.activation_errors.join(" ") : "";
        $("mod-write-btn").disabled = !current || !!reason || trials.busy();
        $("mod-write-reason").textContent = reason;
    }

    function refresh() {
        const state = snapshot();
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
        loading = false;
        updateControls();
        announce("edid-workspace-change");
    }

    function selected() {
        if (loading || original?.origin.connector) {
            invalidate();
            if (!current) refresh();
            notify("The selected connector changed. Read it before applying an override.", "warning");
        } else {
            updateControls();
            announce("edid-workspace-change");
        }
    }

    function selectConnector(name) {
        if (name && !connectors.includes(name)) throw new Error("Select an available connector.");
        if (selector.value === name) return;
        selector.value = name || "";
        selected();
    }

    async function refreshConnectors() {
        const order = ++listing;
        const result = await request("/api/connectors");
        if (order !== listing) return connectors.slice();
        if (!Array.isArray(result.connectors) || !result.connectors.every(name => typeof name === "string")) {
            throw new Error("The connector inventory is unavailable.");
        }
        const previous = selector.value;
        connectors = [...new Set(result.connectors)];
        const options = connectors.map(name => new Option(name, name));
        if (!options.length) options.push(new Option("No connectors found", ""));
        selector.replaceChildren(...options);
        if (connectors.includes(previous)) selector.value = previous;
        selector.disabled = !connectors.length;
        if (previous && previous !== selector.value && (loading || original?.origin.connector)) selected();
        updateControls();
        announce("edid-connectors-change");
        return connectors.slice();
    }

    function leaveSource() {
        if (key && !original?.origin.connector && !drafts.get(key)) ui.forgetHistory(key);
        key = original = current = null;
        bound = false;
    }

    async function load(connector, action, name, expected = null) {
        const order = ++revision;
        loading = true;
        leaveSource();
        refresh();
        notify(connector ? `Reading ${connector}…` : "Reading file…");
        try {
            const data = checked(await action(), connector);
            if (revision !== order || (connector && selector.value !== connector)) throw stale();
            const newKey = drafts.identify(data);
            const saved = expected || drafts.get(newKey);
            const candidate = saved ? await drafts.restore(saved, data) : data;
            if (revision !== order || (connector && selector.value !== connector)) throw stale();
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
            loading = false;
            leaveSource();
            refresh();
            notify(error.message, "error");
            throw error;
        }
    }

    async function replaceSource(action) {
        if (hasEdits()) {
            const reference = snapshot();
            const choice = await ui.dialog({
                title: "Switch source?",
                message: "Reviewed edits stay in Drafts until this tab is closed or reloaded." +
                    (hasPending() ? " Switching discards pending fields." : ""),
                actions: [{label: "Cancel", value: null},
                    {label: hasPending() ? "Discard pending fields" : "Continue", id: "replace-document",
                        value: "replace", danger: hasPending()}],
            });
            if (choice !== "replace") return;
            fresh(reference);
        }
        return action();
    }

    function loadConnector(name, expected = null) {
        if (typeof name !== "string" || !name || !connectors.includes(name)) {
            invalidate();
            throw new Error("Select an available connector and read it again.");
        }
        selector.value = name;
        return load(name, () => post("/api/read/" + encodeURIComponent(name), {}), name, expected);
    }

    function loadFile(file) {
        if (!(file instanceof File)) throw new Error("Choose an EDID file.");
        const body = new FormData();
        body.append("file", file);
        return load(null, () => request("/api/parse", {method: "POST", body}), file.name);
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
        if (action === "review") {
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
                "Draft open offline. Only the original blocks used for Reset differ. These stay in this tab.");
        }
    }

    async function reviewReference(reference, input, operations) {
        fresh(reference);
        const response = await post("/api/modify", {
            original_hex: reference.original_hex, origin: reference.origin,
            edid_hex: input.edid_hex, modifications: operations,
        });
        fresh(reference);
        return checkedEdit(response, original, input);
    }

    async function reviewed(reference, data, operations, pending) {
        const before = reference.data.edid_hex;
        let diff = data.diff;
        if (pending === null) {
            diff = await post("/api/diff", {original_hex: before, modified_hex: data.edid_hex});
            data = freeze({...data, diff});
        }
        const overallDiff = before === reference.original_hex ? diff : await post("/api/diff", {
            original_hex: reference.original_hex, modified_hex: data.edid_hex,
        });
        fresh(reference);
        const changed = !sameCopy(reference.data, data);
        const resetNotice = changed && before === data.edid_hex ?
            "Only the original blocks used for Reset will change." : "";
        const preview = freeze({
            ...reference, data, before_hex: before, overallDiff, operations, pending, changed, resetNotice,
        });
        tickets.add(preview);
        return preview;
    }

    async function prepare(operations = []) {
        const reference = snapshot();
        if (!reference) throw new Error("Read a display or open a file first.");
        if (!Array.isArray(operations)) throw new Error("Edit operations must be an ordered list.");
        const pending = forms.collect();
        const steps = [...pending, ...structuredClone(operations)];
        const data = await reviewReference(reference, reference.data, steps);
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
        const reply = await request("/api/modify", {method:"POST",body});
        fresh(reference);
        const data = checkedEdit(reply, original, reference.data);
        if (!Array.isArray(data.applied) || !data.applied.every(name=>typeof name === "string"))
            throw new Error("The server did not identify the reviewed operations.");
        return reviewed(reference, data, data.applied.map(type=>({type})), JSON.stringify([]));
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

    async function prepareOverride(operation, file) {
        const copy = operation === "copy_extensions";
        const complete = operation === "import_complete_edid";
        const context = complete ? "complete" : copy ? "copy_extensions" : "defaults";
        const reference = snapshot();
        if (!reference || hasEdits())
            throw new Error("Use the unedited original. Save your edits before resetting.");
        const body = new FormData();
        const packet = {original_hex: reference.original_hex, origin: reference.origin};
        body.set(context, new Blob([JSON.stringify(packet)], {type:"application/json"}), context + ".json");
        body.set("file", file);
        const reply = await request("/api/import", {method:"POST", body});
        fresh(reference);
        const data = checked(reply, reference.origin.connector, reference);
        const unchanged = index => data.edid_hex.slice(index * 256, (index + 1) * 256) ===
            reference.original_hex.slice(index * 256, (index + 1) * 256);
        if (complete) {
            // A complete file can replace, move or add blocks. Only an exact
            // match in its original slot gives an extension a known Reset target.
            const blockOrigins = data.document.extensions.map(ext =>
                unchanged(ext.index) ? original.blockOrigins[ext.index - 1] : null);
            return reviewed(reference, {...data, blockOrigins}, [{type:operation}], JSON.stringify([]));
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
        notify("Changes applied in this browser. The original remains available through Reset.");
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
        picker.accept = $("file-input").accept;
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

    async function delivery(replacementId = "") {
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
        return freeze({original_hex: reference.original_hex, origin: reference.origin,
            edid_hex: data.edid_hex, review_token: data.review_token});
    }

    async function verifiedBytes(hex, expected) {
        const bytes = Uint8Array.from(hex.match(/../g), pair => Number.parseInt(pair, 16));
        const hash = await crypto.subtle.digest("SHA-256", bytes);
        const digest = Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, "0")).join("");
        if (digest !== expected) throw new Error("The stored bytes do not match the expected EDID. Read the source again.");
        return bytes;
    }

    async function saveOriginal() {
        const source = snapshot();
        fresh(source);
        const digest = source.origin.original_sha256;
        const bytes = await verifiedBytes(source.original_hex, digest);
        fresh(source);
        const content = ui.node("div");
        content.append(ui.node("p", source.origin.connector
            ? "Linux may have already applied an override when you read this display."
            : "The binary contains the EDID decoded from the file you opened."));
        content.append(ui.node("p", "Keep this copy private. It may contain a serial number. Saving it does not check compatibility or approve installation."));
        content.append(ui.node("p", `${bytes.length} bytes · SHA-256 ${digest}`, "workspace-digest"));
        const action = await ui.dialog({
            title: "Save original EDID?",
            message: `Source · ${source.origin.connector || sourceName}. This copy excludes all browser edits.`,
            content, actions: [
                {label: "Cancel", value: null},
                {label: "Download original", id: "download-original", value: "save"},
            ],
        });
        if (action !== "save") return;
        fresh(source);
        ui.download(new Blob([bytes], {type: "application/octet-stream"}), "edid-original.bin");
        notify("Original EDID download requested. Your edits are unchanged.");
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
        const blob = await exchange("/api/export", {method: "POST", body: JSON.stringify(payload)}, true);
        verifyPreview(preview);
        if (options.format === "bin") {
            const bytes = new Uint8Array(await blob.arrayBuffer());
            if (bytes.length !== data.size_bytes || bytes.some((value, i) =>
                value !== Number.parseInt(data.edid_hex.slice(2 * i, 2 * i + 2), 16))) {
                throw new Error("The download did not match the reviewed EDID.");
            }
        }
        verifyPreview(preview);
        const prefix = options.default_extensions ? "edid-cru-defaults" :
            options.draft ? "edid-draft" : "edid-modified";
        ui.download(blob, `${prefix}.${options.format}`);
        notify("Download requested. Browser edits have not changed.");
    }

    async function reset() {
        if (!current) return;
        const reference = snapshot();
        if (hasEdits()) {
            const action = await ui.dialog({title: "Reset edits?", message:
                "Discard pending and applied edits in this browser and restore the original EDID. Device and boot settings are unchanged.",
            actions: [{label: "Cancel", value: null}, {label: "Reset", value: "reset"}]});
            if (action !== "reset") return;
        }
        fresh(reference);
        current = original;
        revision++;
        refresh();
        notify("Original EDID restored in this browser.");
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

    const ui = api.createWorkspaceUI({run, notify, recall, toggleSections: value => forms.collapse(value)});
    const drafts = api.createWorkspaceDrafts({ui, post, checked, checkedEdit, sameCopy});
    const forms = api.createWorkspaceFields({run, notify, edited, reviewAndApply, ui, catalog});
    const trials = api.createWorkspaceTrials({run, notify, snapshot, fresh, delivery, post, request, ui,
        readyForDevice, hasPending, invalidate, updateControls});

    api.workspace = Object.freeze({
        snapshot, readyForDevice, hasPending, hasEdits, prepare, preparePlan, showPreview, commit, delivery, request,
        prepareDefaults: file => prepareOverride("resolve_defaults", file),
        prepareExtensions: file => prepareOverride("copy_extensions", file), checkedRelinks,
        loadConnector, loadFile, replaceSource, verifiedBytes, exportFile, reset, notify, setMode, dialog: ui.dialog,
        displayDrafts: () => drafts.displays(revision),
        getConnectors: () => connectors.slice(), refreshConnectors, selectConnector, catalog,
        originalDocument: () => original?.document ?? null,
        comparison: ui.comparison, startTrial: trials.start,
    });

    const action = (id, fn) => $(id).addEventListener("click", () => run(fn));
    ui.init();
    forms.init();
    trials.init();
    action("read-btn", () => replaceSource(() => loadConnector(selector.value)));
    action("refresh-btn", refreshConnectors);
    action("mod-preview-btn", reviewAndApply);
    action("mod-apply-btn", reviewAndApply);
    action("mod-reset-btn", reset);
    action("mod-export-btn", exportFile);
    action("save-original-btn", saveOriginal);
    action("review-file-btn", reviewDisplayFile);
    action("settings-btn", ui.settings);
    action("history-btn", () => ui.showHistory(snapshot()));
    action("drafts-btn", showDrafts);
    $("file-label").addEventListener("click", () => $("file-input").click());
    $("file-input").addEventListener("change", event => {
        const file = event.target.files[0];
        event.target.value = "";
        if (file) run(() => replaceSource(() => loadFile(file)));
    });
    selector.addEventListener("change", selected);
    for (const button of document.querySelectorAll("#mode-toggle [data-mode]")) {
        button.addEventListener("click", () => setMode(button.dataset.mode));
    }
    let mode;
    try { mode = localStorage.getItem(modeKey); } catch (_) { /* Quick fix by default. */ }
    setMode(mode);
    refresh();
    window.__edidRecorder?.init({notify, download: ui.download});
    run(refreshConnectors);
})();
