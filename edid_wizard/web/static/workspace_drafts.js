/* Reviewed copies stay in this tab. Only a new read can bind one to a connector. */
(() => {
    "use strict";
    const api = window.EDIDWIZ ||= {};

    api.createWorkspaceDrafts = function ({ui, post, checked, checkedEdit, sameCopy}) {
        const saved = new Map();
        let files = 0;

        function identify(original) {
            const {connector, original_sha256} = original.origin;
            return connector ? connector + "@" + original_sha256 : "file-" + ++files;
        }

        function makeCopyButton(text, label = "Copy") {
            if (typeof ui.copyButton === "function") return ui.copyButton(text, label);
            return ui.button(label, () => {
                navigator.clipboard?.writeText(String(text)).catch(() => {});
            }, "mod-btn mod-btn-secondary mod-btn-compact");
        }

        function renderTechnical(entries, summary = "Technical details & checksums") {
            const clean = entries.filter(item => item && item.value != null && String(item.value).trim() !== "");
            if (!clean.length) return null;
            const open = api.workspace?.getCapabilities?.()?.polkit_available !== true;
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
                row.append(makeCopyButton(text, item.copyLabel || "Copy"));
                details.append(row);
            }
            return details;
        }

        function installationHeadline(record) {
            if (typeof record?.human_label === "string" && record.human_label.trim()) {
                return record.human_label.trim();
            }
            const connector = record?.connector || "";
            const base = record?.display_name && connector && !String(record.display_name).includes(connector)
                ? `${connector} \u00b7 ${record.display_name}`
                : (record?.display_name || connector || "Display");
            const parts = [base];
            if (record?.installed_at) parts.push(String(record.installed_at));
            const state = typeof record?.summary === "string" && record.summary.trim()
                ? record.summary.trim()
                : (record?.pending_confirmation ? "Pending trial" : "Installed");
            parts.push(state);
            if (!record?.effective_hex) parts.push("No current EDID");
            return parts.join(" \u00b7 ");
        }

        function describeDraft(data) {
            const model = data.document?.display_name || data.parsed?.base?.monitor_name ||
                [data.parsed?.base?.manufacturer_id, data.parsed?.base?.model_code].filter(Boolean).join(" ") || "EDID";
            const fields = data.diff?.total_field_changes;
            const bytes = data.diff?.total_byte_changes;
            let state;
            if (data.review?.changed) {
                state = Number.isInteger(fields) && fields > 0
                    ? `Edited copy (${fields} field${fields === 1 ? "" : "s"} changed)`
                    : Number.isInteger(bytes) && bytes > 0
                        ? `Edited copy (${bytes} byte${bytes === 1 ? "" : "s"} changed)`
                        : "Edited copy";
            } else if (Object.keys(data.excludedProperties || {}).length) {
                state = "Tab-only property choices";
            } else {
                state = "Reset tracking changed";
            }
            return {model, summary: `${model} · ${state}`};
        }

        function capture(key, name, original, data) {
            if (sameCopy(data, original)) saved.delete(key);
            else {
                const updatedAt = new Date().toLocaleTimeString();
                const {summary} = describeDraft(data);
                saved.set(key, Object.freeze({key, name, original, data, updatedAt, summary}));
            }
        }

        function packet({key, original, data}, revision) {
            return Object.freeze({key, original_hex: original.edid_hex, origin: original.origin, data, revision});
        }

        function displays(revision) {
            return Object.freeze([...saved.values()].filter(d => d.original.origin.connector && d.data.review.changed)
                .map(d => packet(d, revision)));
        }

        async function restore(draft, original) {
            const {connector} = original.origin;
            if (!connector || draft.original.origin.connector !== connector ||
                draft.original.edid_hex !== original.edid_hex || draft.key !== identify(original)) {
                throw new Error(`The display on ${connector} changed. Read it as a new source or open the draft offline.`);
            }
            const edid_hex = draft.data.edid_hex;
            const response = await post("/api/modify", {original_hex: original.edid_hex,
                origin: original.origin, edid_hex, modifications: []});
            const data = checkedEdit(response, original, draft.data);
            if (data.edid_hex !== edid_hex || sameCopy(data, original) || !data.review.can_draft) {
                throw new Error(`Could not verify the exact draft for ${connector}. Open it offline to inspect the edits.`);
            }
            return data;
        }

        function groupEligible({review}) {
            return review.changed && (review.can_activate || review.can_experimental_activate ||
                (typeof review.replacement_id === "string" && /^[a-f0-9]{32}$/.test(review.replacement_id)));
        }

        async function prepareBatch(selection, revision, check, removals = [], onOriginMismatch = null) {
            const connectors = selection.map(d => d.original.origin.connector);
            if (connectors.some(name => api.statusBar.isMarked(name)) ||
                removals.some(item => connectors.includes(item.connector))) {
                throw new Error("An installation cannot be removed and edited together. Undo its removal mark first.");
            }
            if (typeof api.batch?.review !== "function" || connectors.length < (removals.length ? 1 : 2) ||
                new Set(connectors).size !== connectors.length ||
                selection.some(d => !d.original.origin.connector || !groupEligible(d.data))) {
                throw new Error(removals.length ? "Choose a different eligible draft for each installation." :
                    "Select at least two distinct displays eligible for a trial.");
            }
            const fresh = [];
            for (const draft of selection) {
                const {connector} = draft.original.origin;
                check();
                const original = checked(await post("/api/read/" + encodeURIComponent(connector), {}), connector);
                check();
                if (draft.original.edid_hex !== original.edid_hex) {
                    onOriginMismatch?.(connector);
                }
                const data = await restore(draft, original);
                check();
                if (data.review.replacement_id !== draft.data.review.replacement_id) {
                    throw new Error("The installation on " + connector + " changed. Read and resume this draft again.");
                }
                if (!groupEligible(data)) {
                    throw new Error(`${connector} is no longer eligible for a trial. ${data.review.activation_errors.join(" ")}`);
                }
                fresh.push(packet({key: draft.key, original, data}, revision));
            }
            return Object.freeze(fresh);
        }

        async function chooseRemovals(selection) {
            const displays = new Set(selection.map(d => d.original.origin.connector));
            const bar = api.statusBar;
            if (!await bar.refresh() || bar.problem()) throw new Error("Refresh Installations and try again.");
            const {owners, journal} = bar.removalInventory();
            if (journal) throw new Error("Group changes paused. Check the recovery record. " + journal);
            const eligible = owners.filter(r => !r.transaction_pending && !displays.has(r.connector));
            if (!eligible.length) throw new Error("No other systemd installation is ready for removal. Check Installations.");

            const content = ui.node("div");
            const status = ui.node("p", null, "workspace-warning");
            status.setAttribute("role", "status");
            content.append(status);
            const choices = [];
            const selected = () => choices.filter(c => c.box.checked).map(c => c.record);
            for (const record of eligible) {
                const row = ui.node("div", null, "workspace-option workspace-removal");
                const label = ui.node("label");
                const box = ui.node("input");
                box.type = "checkbox";
                box.value = record.connector;
                choices.push({box, record});
                box.addEventListener("change", () => {
                    const count = selected().length;
                    const total = displays.size + count;
                    document.getElementById("review-mixed-boot").disabled = !count || total > 16;
                    status.textContent = total > 16 ? "Choose up to 16 displays in total." :
                        displays.size + " to install or replace, " + count + " to remove.";
                });
                label.append(box, " " + installationHeadline(record));
                row.append(label);
                if (record.installation_id) {
                    const idDetail = ui.node("small", "ID: ", "workspace-digest");
                    idDetail.append(ui.node("code", record.installation_id));
                    row.append(" ", idDetail);
                }
                content.append(row);
            }
            const action = await ui.dialog({
                title: "Choose startup overrides to remove", content, wide: true,
                message: "Select at least one other installation to remove alongside the selected drafts. " +
                    "Disconnected displays are eligible. You will review every change before saving.",
                actions: [{label: "Cancel", value: null},
                    {label: "Review startup changes", id: "review-mixed-boot", value: "review", disabled: true}],
            });
            return action === "review" ? selected() : null;
        }

        async function choose(active, connectors, trialBusy, pendingEdits = false) {
            const content = ui.node("div");
            const status = ui.node("p", null, "workspace-warning");
            status.setAttribute("role", "status");
            if (pendingEdits) {
                status.textContent = "Pending field edits are active. Undo removal marks or review marked removals now; apply or reset pending edits before resuming, opening offline, or reviewing displays.";
            } else if (trialBusy) {
                status.textContent = "Check the current trial before reviewing more displays. Offline copies are still available.";
            } else if (typeof api.batch?.review !== "function") {
                status.textContent = "Group trials are unavailable.";
            }
            content.append(status);
            const selected = new Set();
            let choice = null;
            const pick = (action, draft) => {
                choice = {action, draft};
                document.getElementById("modal-root").close();
            };
            const marked = api.statusBar.marked();
            const combinable = marked.every(record => record.installed_method === "systemd");
            for (const record of marked) {
                const row = ui.node("article", null, "workspace-draft");
                const markedTitle = typeof record.human_label === "string" && record.human_label.trim()
                    ? record.human_label.trim() + " · marked for removal"
                    : record.connector + " · marked for removal";
                row.append(ui.node("h3", markedTitle),
                    ui.node("p", record.installed_method + " installation"));
                const tech = renderTechnical([
                    {label: "Installation ID", value: record.installation_id, copyLabel: "Copy"},
                ], "Technical details");
                if (tech) row.append(tech);
                row.append(ui.button("Undo removal mark", () => pick("unmark", record), "mod-btn mod-btn-secondary"));
                content.append(row);
            }
            for (const draft of saved.values()) {
                const {key, name, original, data, updatedAt, summary} = draft;
                const {connector, original_sha256} = original.origin;
                const available = connectors.includes(connector);
                const row = ui.node("article", null, "workspace-draft");
                const title = connector || `${name} · File ${key.slice(5)}`;
                const meta = summary || describeDraft(data).summary;
                row.append(ui.node("h3", title + (active === key ? " · current" : "")),
                    ui.node("p", updatedAt ? `${meta} · Saved ${updatedAt}` : meta));
                const techEntries = [
                    {label: "Original SHA-256", value: original_sha256, copyLabel: "Copy"},
                    {label: "Draft SHA-256", value: data.review?.sha256, copyLabel: "Copy"},
                    data.review?.replacement_id ? {label: "Replacement installation ID", value: data.review.replacement_id, copyLabel: "Copy"} : null,
                ];
                const tech = renderTechnical(techEntries);
                if (tech) row.append(tech);
                if (!data.review.changed) row.append(ui.node("p", Object.keys(data.excludedProperties || {}).length ?
                    "Excluded properties stay in this tab. The EDID bytes are unchanged." :
                    "Only saved extension restore points differ. These stay in this tab."));
                else if (!connector) row.append(ui.node("p", "Offline file. Export a copy to keep it."));
                else if (api.statusBar.isMarked(connector)) row.append(ui.node("p",
                    "This saved copy stays in the tab. Undo the removal mark before using the edits on this display."));
                else if (!available) row.append(ui.node("p", "Connector unavailable. Refresh the display list after reconnecting."));
                else if (!groupEligible(data)) row.append(ui.node("p", "Direct trial unavailable. " + data.review.activation_errors.join(" ")));
                else {
                    const label = ui.node("label");
                    const input = ui.node("input");
                    input.type = "checkbox";
                    input.disabled = pendingEdits || trialBusy || typeof api.batch?.review !== "function";
                    input.addEventListener("change", () => {
                        if (input.checked) selected.add(draft);
                        else selected.delete(draft);
                        const distinct = new Set([...selected].map(d => d.original.origin.connector));
                        status.textContent = distinct.size === selected.size ? "" : "Choose only one copy per connector.";
                        document.getElementById("drafts-review").disabled =
                            pendingEdits || distinct.size < 2 || distinct.size !== selected.size;
                        document.getElementById("drafts-combine").disabled =
                            pendingEdits || !combinable || !distinct.size || distinct.size + (marked.length || 1) > 16 ||
                            distinct.size !== selected.size;
                    });
                    label.append(input, "Include " + connector + (data.review.can_activate ?
                        " in a display trial" : (data.review.can_experimental_activate && !data.review.replacement_id) ?
                        " in an experimental display trial" : " in a next-boot replacement only"));
                    row.append(label);
                }
                const actions = ui.node("div", null, "workspace-draft-actions");
                if (available) {
                    const resumeBtn = ui.button("Read and resume", () => pick("resume", draft));
                    resumeBtn.disabled = pendingEdits;
                    actions.append(resumeBtn);
                    if (!api.statusBar.isMarked(connector) && groupEligible(data)) {
                        const installBtn = ui.button("Read and review installation", () => pick("review-install", draft), "mod-btn mod-btn-secondary");
                        installBtn.disabled = pendingEdits || trialBusy;
                        actions.append(installBtn);
                    }
                }
                const offlineBtn = ui.button("Open offline", () => pick("offline", draft));
                offlineBtn.disabled = pendingEdits;
                actions.append(offlineBtn,
                    ui.button("Discard", () => pick("discard", draft), "mod-btn mod-btn-secondary"));
                row.append(actions);
                content.append(row);
            }
            const action = await ui.dialog({title: "Saved copies in this tab", wide: true, content,
                message: "Reloading or closing this tab clears saved copies and removal marks. " +
                    (marked.length ? "Review removals separately" + (combinable ?
                        " or combine them with selected edits on other displays." : ". Only systemd supports group changes.") :
                        "Select two or more displays for a trial, or combine saved copies with systemd removals."),
                actions: [{label: "Close", value: null},
                    ...(marked.length ? [{label: "Review marked removals", id: "drafts-remove", value: "remove",
                        disabled: trialBusy || marked.length > 16}] : []),
                    {label: marked.length ? "Review edits and removals" : "Combine with removals\u2026",
                        id: "drafts-combine", value: "combine", disabled: true},
                    {label: "Review selected displays", id: "drafts-review", value: "review", disabled: true}]});
            if (action === "remove") return {action, removals: marked};
            if (action === "combine") {
                if (pendingEdits) return null;
                const selection = [...selected];
                const removals = marked.length ? marked : await chooseRemovals(selection);
                return removals && {action: "review", selection, removals};
            }
            return action === "review" ? (pendingEdits ? null : {action, selection: [...selected]}) : choice;
        }

        return {identify, capture, restore, displays, choose, prepareBatch,
            get size() { return saved.size; },
            get: key => saved.get(key),
            clear: () => saved.clear(),
            discard(key) {
                saved.delete(key);
                ui.forgetHistory(key);
            },
        };
    };
})();
