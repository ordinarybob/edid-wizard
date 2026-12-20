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

    api.baseDescriptorConflict = function (base, tag) {
        const slots = base.descriptors.flatMap((d, i) => d.tag === tag ? [i + 1] : []);
        if (slots.length < 2) return "";
        return "Descriptor 0x" + tag.toString(16).toUpperCase() + " appears in slots " + slots.join(", ") +
            ". In Resolutions → Base EDID → Four descriptor slots, review the copies and remove extras before editing.";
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
        const reasons = (refresh, depth = refresh) => ({
            cap_refresh: refresh, set_vrr_goal: refresh, limit_color_depth: depth,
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

    api.createWorkspaceUI = function ({run, notify, recall, toggleSections}) {
        const modal = byId("modal-root");
        const drawer = byId("history-drawer");
        const fields = byId("document-fields");
        const hex = byId("hex-viewer");
        const tip = byId("workspace-tooltip");
        const histories = new Map();
        let tipTarget = null;
        let byteNodes = [];
        let highlighted = [];
        let markedRow = null;
        let modalBusy = false;
        let preferences = {collapse: false, highlight: true};
        const prefKey = "edid-wizard-display-prefs";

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
            tipTarget = null;
        }

        function showTip(event) {
            const target = event.target.closest?.("[data-tooltip-key]");
            if (!target || target === tipTarget) return;
            hideTip();
            const info = window.TOOLTIPS?.[target.dataset.tooltipKey];
            if (!info?.description) return;
            const ids = (target.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
            target.setAttribute("aria-describedby", [...new Set([...ids, tip.id])].join(" "));
            tipTarget = target;
            tip.replaceChildren(node("b", info.label), node("p", info.description));
            if (info.impact) tip.append(node("p", info.impact));
            const container = target.closest("dialog") || document.body;
            container.append(tip);
            tip.hidden = false;
            const box = target.getBoundingClientRect();
            const left = Math.max(8, Math.min(box.left, innerWidth - tip.offsetWidth - 8));
            const below = box.bottom + 8;
            tip.style.left = left + "px";
            tip.style.top = (below + tip.offsetHeight < innerHeight ? below : Math.max(8, box.top - tip.offsetHeight - 8)) + "px";
        }

        function dialog({title, message, content, actions, wide = false, error = false, signal}) {
            if (signal?.aborted) return Promise.resolve(null);
            if (modalBusy) return Promise.reject(new Error("Finish the open dialog before starting another action."));
            hideTip();
            const body = byId("modal-body");
            const footer = byId("modal-footer");
            byId("modal-title").textContent = title;
            modal.classList.toggle("modal-dialog--diff", wide);
            modal.setAttribute("role", error ? "alertdialog" : "dialog");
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
                    hideTip();
                    body.replaceChildren();
                    footer.replaceChildren();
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
                    body.scrollTop = 0;
                    byId("modal-close").focus({preventScroll: true});
                } catch (reason) {
                    modal.removeEventListener("close", finished);
                    signal?.removeEventListener("abort", dismiss);
                    reject(reason);
                }
            });
        }

        function renderReview(data, digestPrefix = "") {
            const block = node("div", null, "workspace-review");
            const review = data.review;
            block.append(node("p",
                `${digestPrefix}${data.size_bytes} bytes · SHA-256 ${review.sha256}`, "workspace-digest"));
            const notices = new Set([...review.errors, ...review.draft_errors, ...review.activation_errors]);
            if (notices.size) {
                block.append(node("strong", review.replacement_id ?
                    "Use Review installation to replace the current override. Direct testing is blocked." :
                    "Device use is blocked", "workspace-warning"));
                for (const issue of notices) block.append(node("p", issue, "workspace-warning"));
            }
            // A blocking reason may also appear among the warnings. Keep it visible above.
            for (const [title, warnings, expanded] of [
                ["New warnings", review.new_warnings, true],
                ["Warnings from the original", review.existing_warnings, false],
            ]) {
                const messages = warnings.filter(item => !notices.has(item));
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
            if (data) wrapper.append(renderReview(data, digestPrefix));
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
                    const name = node("th", field.field, "diff-field");
                    name.scope = "row";
                    const key = field.field.split(".").at(-1);
                    if (window.TOOLTIPS?.[key]) {
                        const help = node("span", " ⓘ", "diff-field-info");
                        help.dataset.tooltipKey = key;
                        help.tabIndex = 0;
                        help.setAttribute("role", "img");
                        help.setAttribute("aria-label", "Field information");
                        name.append(help);
                    }
                    row.append(name, node("td", readable(field.original), "diff-before"),
                        node("td", readable(field.modified), "diff-after"));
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

        function extensionDefaults(content, data, format, draft) {
            const eligible = data.review.default_extension_indices;
            if (!data.review.valid_export || !eligible?.length) return () => [];
            const panel = node("fieldset");
            panel.id = "mod-export-defaults";
            panel.append(node("legend", "Use original extensions in CRU"),
                node("p", "Use unchanged blocks from the matching original. Leave all clear for a complete file."));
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
                panel.hidden = draft.checked || !["dat", "txt", "csv"].includes(format.value);
                if (panel.hidden || event?.target === format) {
                    for (const input of boxes.values()) input.checked = false;
                }
                const indices = selected();
                let last = data.document.extensions.length;
                while (indices.includes(last)) last--;
                status.hidden = !indices.length;
                status.textContent = indices.map(index => "Block " + index +
                    (index > last ? " will be omitted." : " will be blank.")).join(" ") +
                    (indices.some(index => index <= last) ? " Each blank block contains 128 zero bytes." : "") +
                    ` To reopen this partial ${format.value.toUpperCase()} file, ` +
                    "load the matching original and choose Resolve defaults. " +
                    "CRU leaves these blocks to the Windows driver and may rewrite other fields. " +
                    "Keep the original and the complete EDID.";
            };
            for (const control of [format, draft, panel]) control.addEventListener("change", update);
            update();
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
            const prompt = node("label", "File format ");
            prompt.htmlFor = select.id;
            prompt.append(select);
            content.append(node("p",
                "Keep this file private. It may contain a serial number or other display identifiers."), prompt);
            const draft = node("input");
            draft.type = "checkbox";
            draft.id = "mod-export-draft";
            draft.disabled = !review.can_draft;
            const warning = node("label", null, "workspace-draft-label");
            warning.append(draft, " Save an offline draft. This does not establish compatibility with a display.");
            content.append(warning);
            const selectedDefaults = extensionDefaults(content, data, select, draft);
            if (!review.valid_export && review.can_draft) {
                content.append(node("p", "Only a draft can be saved. Select the checkbox to acknowledge the warning.",
                    "workspace-warning"));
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
            draft.addEventListener("change", () => {
                byId("export-download").disabled = draft.checked ? !review.can_draft : !review.valid_export;
            });
            if (await modalResult !== "download") return null;
            const options = {format: select.value, draft: draft.checked};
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
                    "Read a connector or open a file to inspect its EDID.", "placeholder"));
                hex.replaceChildren();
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
                const list = section(fragment, `Warnings (${data.warnings.length})`);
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
                const {brightness_ranges = [], ...decoded} = ext.decoded ||
                    {error: ext.error || "Preserved as raw bytes"};
                const extensionRanges = decoded.standard_timings
                    ? {standard_timings: standardRanges(decoded.standard_timings, block)} : {};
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

        function remember(snapshot, operations) {
            const title = operations.map(op => label(op.type)).join(", ");
            const history = histories.get(snapshot.key) || [];
            history.unshift({
                title: title || "Reviewed copy",
                time: new Date().toLocaleTimeString(),
                edid_hex: snapshot.data.edid_hex,
                blockOrigins: snapshot.data.blockOrigins,
            });
            history.length = Math.min(history.length, 10);
            histories.set(snapshot.key, history);
        }

        function showHistory(snapshot) {
            if (!snapshot) throw new Error("Load an EDID first.");
            const entries = histories.get(snapshot.key) || [];
            byId("history-drawer-connector").textContent = snapshot.origin.connector || "this file";
            const list = byId("history-drawer-list");
            list.replaceChildren();
            if (!entries.length) list.append(node("p", "No applied edits for this source yet.", "mod-empty"));
            for (const entry of entries) {
                const card = node("article", null, "history-entry");
                card.append(node("h3", entry.title, "history-entry-summary"), node("p", entry.time, "history-entry-ts"));
                const view = node("details");
                view.append(node("summary", "View bytes"),
                    node("pre", entry.edid_hex.match(/.{1,32}/g).join("\n"), "history-hex-dump"));
                const actions = node("div", null, "history-entry-actions");
                actions.append(button("Review and restore", () => {
                    drawer.close();
                    run(() => recall(snapshot, entry));
                }), button("Remove", () => {
                    entries.splice(entries.indexOf(entry), 1);
                    showHistory(snapshot);
                    byId("history-drawer-close").focus();
                }));
                card.append(view, actions);
                list.append(card);
            }
            if (!drawer.open) drawer.showModal();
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
            preferences = {collapse: inputs.collapse.checked, highlight: inputs.highlight.checked};
            toggleSections(preferences.collapse);
            if (!preferences.highlight) mark();
            // An operation can fail while Settings owns the dialog. Leave its recovery steps visible.
            try {
                localStorage.setItem(prefKey, JSON.stringify(preferences));
                notify("Display settings saved.", "info", {preserveAlert: true});
            } catch (_) {
                notify("Storage is unavailable. Settings will last until you reload.", "warning", {preserveAlert: true});
            }
        }

        function init() {
            byId("modal-close").addEventListener("click", () => modal.close());
            byId("history-drawer-close").addEventListener("click", () => drawer.close());
            drawer.addEventListener("close", () => drawer.classList.remove("open"));
            for (const panel of [modal, drawer]) {
                panel.addEventListener("click", event => {
                    if (event.target !== panel) return;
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
            document.addEventListener("pointerover", showTip);
            document.addEventListener("focusout", hideTip);
            document.addEventListener("pointerout", event => {
                if (tipTarget?.contains(event.target)) hideTip();
            });
            document.addEventListener("scroll", hideTip, true);
            document.addEventListener("keydown", event => {
                if (event.key === "Escape" && tipTarget) {
                    event.preventDefault();
                    event.stopImmediatePropagation();
                    hideTip();
                }
            }, true);
        }
        return {
            node, button, dialog, display, renderReview, comparison, remember, showHistory, settings,
            showPreview, chooseExport, download, init,
            forgetHistory: key => histories.delete(key),
            collapsed: () => preferences.collapse,
        };
    };
})();
