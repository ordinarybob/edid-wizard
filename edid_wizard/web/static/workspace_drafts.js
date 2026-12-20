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

        function capture(key, name, original, data) {
            if (sameCopy(data, original)) saved.delete(key);
            else saved.set(key, Object.freeze({key, name, original, data}));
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
            return review.changed && (review.can_activate || (typeof review.replacement_id === "string" &&
                /^[a-f0-9]{32}$/.test(review.replacement_id)));
        }

        async function prepareBatch(selection, revision, check, removals = []) {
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
                const label = ui.node("label", null, "workspace-option workspace-removal");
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
                label.append(box, " " + record.connector + " ", ui.node("code", record.installation_id, "workspace-digest"),
                    record.pending_confirmation ? " Pending trial" : " Installed",
                    record.effective_hex ? "" : " \u00b7 No current EDID");
                content.append(label);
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

        async function choose(active, connectors, trialBusy) {
            const content = ui.node("div");
            const status = ui.node("p", null, "workspace-warning");
            status.setAttribute("role", "status");
            if (trialBusy) status.textContent = "Check the current trial before reviewing more displays. Offline drafts are still available.";
            else if (typeof api.batch?.review !== "function") status.textContent = "Group trials are unavailable.";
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
                row.append(ui.node("h3", record.connector + " · marked for removal"),
                    ui.node("p", record.installed_method + " · " + record.installation_id, "workspace-digest"),
                    ui.button("Undo removal mark", () => pick("unmark", record), "mod-btn mod-btn-secondary"));
                content.append(row);
            }
            for (const draft of saved.values()) {
                const {key, name, original, data} = draft;
                const {connector, original_sha256} = original.origin;
                const available = connectors.includes(connector);
                const row = ui.node("article", null, "workspace-draft");
                const title = connector || `${name} · File ${key.slice(5)}`;
                row.append(ui.node("h3", title + (active === key ? " · current" : "")),
                    ui.node("p", `${data.document?.display_name || data.parsed.base.monitor_name || "EDID"} · Original ${original_sha256.slice(0, 12)} · Draft ${data.review.sha256.slice(0, 12)}`));
                if (!data.review.changed) row.append(ui.node("p", Object.keys(data.excludedProperties || {}).length ?
                    "Excluded properties stay in this tab. The EDID bytes are unchanged." :
                    "Only the original blocks used for Reset differ. These stay in this tab."));
                else if (!connector) row.append(ui.node("p", "Offline file. Export a copy to keep it."));
                else if (api.statusBar.isMarked(connector)) row.append(ui.node("p",
                    "This draft stays in the tab. Undo the removal mark before using the edits on this display."));
                else if (!available) row.append(ui.node("p", "Connector unavailable. Refresh the display list after reconnecting."));
                else if (!groupEligible(data)) row.append(ui.node("p", "Direct trial unavailable. " + data.review.activation_errors.join(" ")));
                else {
                    const label = ui.node("label");
                    const input = ui.node("input");
                    input.type = "checkbox";
                    input.disabled = trialBusy || typeof api.batch?.review !== "function";
                    input.addEventListener("change", () => {
                        if (input.checked) selected.add(draft);
                        else selected.delete(draft);
                        const distinct = new Set([...selected].map(d => d.original.origin.connector));
                        status.textContent = distinct.size === selected.size ? "" : "Choose only one draft per connector.";
                        document.getElementById("drafts-review").disabled =
                            distinct.size < 2 || distinct.size !== selected.size;
                        document.getElementById("drafts-combine").disabled =
                            !combinable || !distinct.size || distinct.size + (marked.length || 1) > 16 ||
                            distinct.size !== selected.size;
                    });
                    label.append(input, "Include " + connector + (data.review.can_activate ?
                        " in a display trial" : " in a next-boot replacement only"));
                    row.append(label);
                }
                const actions = ui.node("div", null, "workspace-draft-actions");
                if (available) actions.append(ui.button("Read and resume", () => pick("resume", draft)));
                actions.append(ui.button("Open offline", () => pick("offline", draft)),
                    ui.button("Discard", () => pick("discard", draft), "mod-btn mod-btn-secondary"));
                row.append(actions);
                content.append(row);
            }
            const action = await ui.dialog({title: "Drafts in this tab", wide: true, content,
                message: "Reloading or closing this tab clears drafts and removal marks. " +
                    (marked.length ? "Review removals separately" + (combinable ?
                        " or combine them with selected edits on other displays." : ". Only systemd supports group changes.") :
                        "Select two or more displays for a trial, or combine drafts with systemd removals."),
                actions: [{label: "Close", value: null},
                    ...(marked.length ? [{label: "Review marked removals", id: "drafts-remove", value: "remove",
                        disabled: trialBusy || marked.length > 16}] : []),
                    {label: marked.length ? "Review edits and removals" : "Combine with removals\u2026",
                        id: "drafts-combine", value: "combine", disabled: true},
                    {label: "Review selected displays", id: "drafts-review", value: "review", disabled: true}]});
            if (action === "remove") return {action, removals: marked};
            if (action === "combine") {
                const selection = [...selected];
                const removals = marked.length ? marked : await chooseRemovals(selection);
                return removals && {action: "review", selection, removals};
            }
            return action === "review" ? {action, selection: [...selected]} : choice;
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
