/* Guided edits share the workspace's signed source, typed plans and review. */
(() => {
    "use strict";

    const registry = Object.create(null);
    const byId = id => document.getElementById(id);
    const workspace = () => window.EDIDWIZ.workspace;
    let active = null;

    function node(tag, text, cls) {
        const el = document.createElement(tag);
        if (text !== undefined && text !== null) el.textContent = String(text);
        if (cls) el.className = cls;
        return el;
    }

    function add(parent, tag, text, cls) {
        const el = node(tag, text, cls);
        parent.append(el);
        return el;
    }

    function button(parent, title, handler, cls = "wiz-chip") {
        const control = add(parent, "button", title, cls);
        control.type = "button";
        control.addEventListener("click", handler);
        return control;
    }

    function group(parent, legend, hint) {
        const box = add(parent, "fieldset", null, "wiz-box");
        add(box, "legend", legend);
        if (hint) add(box, "p", hint, "wiz-help");
        return box;
    }

    function visible(control, show) {
        const wrapper = control.closest(".wiz-field") || control;
        wrapper.hidden = !show;
        control.disabled = !show;
    }

    function field(parent, key, label, control, opts = {}) {
        const wrapper = add(parent, "div", null, "wiz-field");
        const title = add(wrapper, "label", label);
        control.id = "wiz-" + key;
        control.name = key;
        title.htmlFor = control.id;
        if (control.type === "checkbox") {
            wrapper.classList.add("wiz-checkbox");
            wrapper.prepend(control);
        } else {
            wrapper.append(control);
        }
        if (opts.tip) {
            control.dataset.tooltipKey = opts.tip;
            const info = window.TOOLTIPS?.[opts.tip];
            if (info?.description) control.title = info.description;
        }
        if (opts.limit) control.dataset.limitKey = opts.limit;
        if (opts.note) {
            const note = add(wrapper, "span", opts.note, "wiz-help");
            note.id = control.id + "-note";
            control.setAttribute("aria-describedby", note.id);
        }
        return control;
    }

    function numeric(parent, key, label, opts = {}) {
        const el = node("input");
        el.type = "number";
        el.step = opts.decimal ? "any" : "1";
        el.inputMode = opts.decimal ? "decimal" : "numeric";
        if (opts.min !== undefined) el.min = String(opts.min);
        if (opts.max !== undefined) el.max = String(opts.max);
        if (opts.value != null) el.value = String(opts.value);
        if (opts.placeholder != null) el.placeholder = String(opts.placeholder);
        el.required = !opts.optional;
        return field(parent, key, label, el, opts);
    }

    function invalid(input, message) {
        const error = new Error(message);
        error.control = input;
        throw error;
    }

    function read(input) {
        const text = input.value;
        const label = input.labels?.[0]?.textContent || input.name;
        if (input.validity?.badInput) invalid(input, "Enter a valid number for " + label + ".");
        if (!text && !input.required) return undefined;
        const integer = input.step !== "any";
        const pattern = integer ? /^\d+$/ : /^(?:\d+(?:\.\d+)?|\.\d+)(?:[Ee][+-]?\d+)?$/;
        const value = Number(text);
        if (!pattern.test(text) || !Number.isFinite(value) || (integer && !Number.isSafeInteger(value))) {
            invalid(input, "Enter a " + (integer ? "whole number" : "number") + " for " + label + ".");
        }
        if (input.min && value < Number(input.min)) invalid(input, label + " must be at least " + input.min + ".");
        if (input.max && value > Number(input.max)) invalid(input, label + " cannot exceed " + input.max + ".");
        return value;
    }

    function select(parent, key, label, choices, opts = {}) {
        const el = node("select");
        for (const [value, title] of choices) el.add(new Option(title, String(value)));
        if (opts.value !== undefined) el.value = String(opts.value);
        return field(parent, key, label, el, opts);
    }

    function check(parent, key, label, checked = false, opts = {}) {
        const el = node("input");
        el.type = "checkbox";
        el.checked = Boolean(checked);
        return field(parent, key, label, el, opts);
    }

    function list(parent, messages, cls = "wiz-help") {
        const ul = add(parent, "ul", null, cls);
        for (const message of messages) add(ul, "li", message);
        return ul;
    }

    function ctaGroups(doc) {
        const groups = [];
        for (const ext of doc.extensions) {
            if (ext.error || !ext.decoded) continue;
            const {index, decoded} = ext;
            if (ext.tag === 2 && decoded.revision === 3) {
                groups.push({extension: index, label: "CTA block " + index, rows: decoded.records, free: ext.free});
            } else if (ext.tag === 0x70) {
                for (const row of ext.records.filter(r => r.tag === 0x81)) {
                    const rows = decoded.nested_cta_records.filter(r => r.record_index === row.index);
                    const label = "DisplayID block " + index + " · CTA collection " + (row.index + 1);
                    groups.push({extension: index, collection: row.index, label, rows, free: ext.free});
                }
            }
        }
        return groups;
    }

    function adaptiveRefresh(data) {
        let hasAdaptiveSync = false, hasDynamicVideo = false;
        const rows = [], features = [];
        const append = (source, low, high) => rows.push(source + " · " + low + " Hz to "
            + (high ? high + " Hz" : "the active mode rate"));
        if (data.drm_vrr_range) {
            append("Linux DisplayPort range (base EDID)", data.drm_vrr_range.min_hz, data.drm_vrr_range.max_hz);
        }
        for (const {rows: records, label} of ctaGroups(data)) {
            for (const {decoded: block} of records) {
                if (block?.vrr_enabled) append(label + " HDMI VRR", block.vrr_min_hz, block.vrr_max_hz);
                if (block?.cinema_vrr) features.push(label + " CinemaVRR");
                if (block?.qms) features.push(label + " Quick Media Switching (QMS)");
                if (block?.freesync_supported) {
                    append(label + " AMD FreeSync", block.min_refresh_rate_hz, block.max_refresh_rate_hz);
                }
            }
        }
        for (const ext of data.extensions.filter(e => e.tag === 0x70 && e.decoded)) {
            for (const band of ext.decoded.adaptive_sync) {
                hasAdaptiveSync = true;
                const label = "DisplayID " + ext.index + " Adaptive-Sync";
                if (band.min_hz === 0) rows.push(label + " · minimum code 0, maximum " + band.max_hz + " Hz");
                else append(label, band.min_hz, band.max_hz);
                if (band.calculated_rates) rows.push("Calculated rates · " + band.calculated_rates);
            }
            for (const band of ext.decoded.timing_ranges.filter(r => r.min_h_khz === null)) {
                hasDynamicVideo = true;
                rows.push("DisplayID " + ext.index + " dynamic video · " + band.min_hz
                    + " Hz to " + band.max_hz + " Hz");
            }
        }
        return {entries: rows.concat(features), hasRange: rows.length > 0, hasAdaptiveSync, hasDynamicVideo};
    }

    const tools = Object.freeze({
        node, add, group, button, visible, numeric, invalid, read, select, check, list, ctaGroups, adaptiveRefresh,
    });

    function registerWizard(spec) {
        if (!spec?.id || !spec.title || typeof spec.build !== "function" || registry[spec.id]) {
            throw new Error("Invalid or duplicate guided edit");
        }
        registry[spec.id] = Object.freeze(spec);
    }

    function sameRevision(session) {
        return active === session && workspace().snapshot()?.revision === session.revision;
    }

    function setError(message = "", control) {
        const box = byId("wiz-error");
        box.textContent = message;
        box.hidden = !message;
        if (message) (control || box).focus();
    }

    function busy(session, message = "") {
        session.waiting = Boolean(message);
        byId("wiz-content").setAttribute("aria-busy", String(session.waiting));
        byId("wiz-settings").inert = session.waiting || session.stale;
        byId("wiz-review").inert = session.waiting || session.stale;
        byId("wiz-status").textContent = message;
        byId("wiz-status").hidden = !message;
        byId("wiz-cancel").disabled = !!session.committing;
        byId("wiz-back").disabled = session.waiting || session.stale;
        byId("wiz-next").disabled = session.waiting || session.stale || !!session.blocked;
    }

    function fail(session, error) {
        if (active !== session) return;
        session.committing = false;
        if (!sameRevision(session)) {
            session.stale = true;
            session.preview = null;
            session.form?.probe?.clear();
            error = new Error("The document or pending fields changed. Cancel and start a new review.");
        }
        busy(session);
        setError(error.message, error.control);
    }

    function stage(session, review) {
        const {spec} = session;
        byId("wiz-settings").hidden = review;
        byId("wiz-review").hidden = !review;
        byId("wiz-stage").hidden = !spec;
        byId("wiz-steps").textContent = review ? "Step 2 of 2" : "Step 1 of 2";
        byId("wiz-progress").value = review ? 2 : 1;
        byId("wiz-title").textContent = review ? "Review " + spec.reviewTitle : spec?.title || "Guided edits";
        byId("wiz-intro").textContent = review
            ? "Apply changes to the browser copy. Export or test on a display separately."
            : spec?.description || "Choose a task for this EDID. Review each edit before applying it.";
        byId("wiz-next").hidden = !spec || !session.form;
        byId("wiz-next").textContent = review ? "Apply changes" : "Review changes";
        byId("wiz-back").hidden = !review;
        byId("wiz-content").scrollTop = 0;
        setError();
        busy(session);
        byId("wiz-title").focus({preventScroll: true});
    }

    function exitWizard() {
        if (!active || active.committing) return;
        const {returnTo} = active;
        active = null;
        byId("wizard-dialog").close();
        byId("wiz-settings").replaceChildren();
        byId("wiz-review").replaceChildren();
        if (returnTo?.isConnected && !returnTo.disabled) returnTo.focus({preventScroll: true});
    }

    async function launchWizard(id) {
        if (active?.spec || active?.waiting) return;
        const ws = workspace();
        const returnTo = active?.returnTo || document.activeElement;
        // Opening a modal blurs the focused field. Commit its change event
        // before binding this wizard to a particular document revision.
        if (!active && returnTo?.matches("#mod-panels input, #mod-panels select")) returnTo.blur();
        const snapshot = ws.snapshot();
        if (!snapshot || !snapshot.data?.document) {
            ws.notify("Read a display or open a file before using a guided edit.", "warning");
            return;
        }
        const spec = id ? registry[id] : null;
        if (id && !spec) {
            ws.notify("This guided edit is unavailable.", "error");
            return;
        }
        const session = {
            spec, revision: snapshot.revision, returnTo,
            waiting: false, stale: false, blocked: false,
        };
        active = session;
        const dialog = byId("wizard-dialog");
        const root = byId("wiz-settings");
        root.replaceChildren();
        byId("wiz-review").replaceChildren();
        stage(session, false);
        if (!dialog.open) dialog.showModal();
        if (!spec) {
            const choices = add(root, "div", null, "wiz-menu");
            for (const item of Object.values(registry)) {
                const pick = button(choices, "", () => launchWizard(item.id), "wiz-choice");
                add(pick, "strong", item.title);
                add(pick, "span", item.description);
            }
            return;
        }
        busy(session, "Reading the current edit…");
        try {
            const pending = ws.hasPending();
            const data = pending ? (await ws.prepare([])).data : snapshot.data;
            if (!sameRevision(session)) return fail(session, new Error());
            const catalog = spec.catalog ? await ws.catalog() : null;
            if (!sameRevision(session)) return fail(session, new Error());
            session.baseline = data.edid_hex;
            if (pending) add(root, "p", "The review will include your pending field edits.", "wiz-warning");
            const limit = {cap_refresh: "cap_refresh", "fix-vrr-range": "set_vrr_goal",
                "limit-color-depth": "limit_color_depth"}[id];
            const reason = limit && window.EDIDWIZ.limitRestrictions(data.document)[limit];
            if (reason) add(root, "p", reason, "wiz-warning");
            else session.form = spec.build({root, doc: data.document, catalog, ui: tools});
            session.form?.probe?.trigger.addEventListener("click", changeTiming);
            session.blocked = !session.form;
            stage(session, false);
        } catch (error) {
            fail(session, error);
        }
    }

    function completeDiff(diff) {
        return Array.isArray(diff?.field_diffs) && Array.isArray(diff.byte_changes)
            && diff.total_field_changes === diff.field_diffs.length
            && diff.total_byte_changes === diff.byte_changes.filter(row => row.offset !== "length_mismatch").length;
    }

    function checkPreview(session, preview) {
        const {data, revision, overallDiff} = preview || {};
        const {review, diff, edid_hex: hex, document: doc} = data || {};
        if (revision !== session.revision || !data?.review_token || !doc?.sha256
            || !review || doc.sha256 !== review.sha256 || typeof hex !== "string"
            || hex.length < 256 || hex.length % 256 || !/^[\da-f]+$/i.test(hex)
            || !completeDiff(diff) || !completeDiff(overallDiff)
            || !Array.isArray(doc.unresolved) || !Array.isArray(doc.modes)
            || ![review.new_warnings, review.existing_warnings,
                review.errors, review.draft_errors, review.activation_errors].every(Array.isArray)
            || ![review.can_draft, review.valid_export, review.can_activate].every(v => typeof v === "boolean")) {
            throw new Error("The server returned an incomplete review. Try the edit again.");
        }
        if (hex === session.baseline || !diff.total_byte_changes) {
            throw new Error("This setting leaves the EDID unchanged. Choose different values or cancel.");
        }
        if (doc.unresolved.length) throw new Error("Some timings could not be verified. " + doc.unresolved.join(" "));
    }

    function showReview(session, preview, steps) {
        const {data, overallDiff} = preview;
        const {review, diff} = data;
        const body = byId("wiz-review");
        body.replaceChildren();
        const summary = add(body, "div", null, "wiz-summary");
        session.form.summarize(summary, data.document, steps);
        session.blocked = !review.can_draft;
        session.consent = null;
        if (review.replacement_id) {
            add(body, "p", "The saved original supports this edit. Use Review installation to replace the active override.",
                "wiz-warning");
        } else if (!review.valid_export && review.can_draft) {
            session.consent = check(body, "draft", "Keep this as a draft only. Normal export and display use are blocked.");
            session.blocked = true;
            session.consent.addEventListener("change", () => {
                session.blocked = !session.consent.checked;
                busy(session);
            });
        } else if (!review.can_activate && review.valid_export) {
            add(body, "p", "File export is available. This edit cannot be applied to the display.", "wiz-warning");
        }
        const ws = workspace();
        body.append(ws.comparison(data, diff));
        if (overallDiff !== diff) {
            const details = add(body, "details");
            add(details, "summary", "Compare all edits with the original");
            details.append(ws.comparison(null, overallDiff));
        }
        session.preview = preview;
        stage(session, true);
        if (session.consent) byId("wiz-next").textContent = "Keep draft";
    }

    async function changeTiming(event) {
        const session = active;
        if (!session?.form?.transition || session.waiting || session.preview || session.stale) return;
        if (!sameRevision(session)) return fail(session, new Error());
        try {
            const calculate = session.form.transition(event);
            if (!calculate) return;
            setError();
            const [step] = session.form.collect();
            busy(session, "Calculating the current timing…");
            const fill = await calculate(step, () => {
                if (!sameRevision(session)) throw new Error("The timing changed.");
            }, session.baseline);
            if (!sameRevision(session)) return fail(session, new Error());
            fill();
            busy(session);
            event.target.focus({preventScroll:true});
        } catch (error) {
            fail(session, error);
        }
    }

    async function advance() {
        const session = active;
        if (!session?.form || session.waiting || session.stale || session.blocked) return;
        if (!sameRevision(session)) return fail(session, new Error());
        setError();
        try {
            if (!session.preview) {
                const steps = session.form.collect();
                if (!steps.length) throw new Error("Choose at least one change before review.");
                busy(session, "Checking the proposed EDID…");
                const preview = await workspace().prepare(steps);
                if (!sameRevision(session)) return fail(session, new Error());
                checkPreview(session, preview);
                showReview(session, preview, steps);
                return;
            }
            if (session.consent && !session.consent.checked) throw new Error("Confirm draft-only use first.");
            session.committing = true;
            busy(session, "Applying the reviewed edit…");
            await workspace().commit(session.preview);
            session.committing = false;
            exitWizard();
            document.dispatchEvent(new CustomEvent("edid-wizard-committed", {detail: {id: session.spec.id}}));
        } catch (error) {
            fail(session, error);
        }
    }

    function update() {
        const snapshot = workspace().snapshot();
        const btn = byId("wizards-btn");
        btn.disabled = !snapshot;
        btn.title = snapshot ? "Open guided edits" : "Read a display or open a file first";
        if (active && !active.committing && !sameRevision(active)) fail(active, new Error());
    }

    document.addEventListener("DOMContentLoaded", () => {
        const dialog = byId("wizard-dialog");
        byId("wizards-btn").addEventListener("click", () => launchWizard());
        const clearTiming = () => active?.form?.probe?.clear();
        byId("wiz-settings").addEventListener("input", clearTiming, true);
        byId("wiz-settings").addEventListener("change", clearTiming);
        byId("wiz-settings").addEventListener("change", changeTiming);
        byId("wiz-next").addEventListener("click", advance);
        byId("wiz-cancel").addEventListener("click", exitWizard);
        byId("wiz-back").addEventListener("click", () => {
            if (!active?.preview || active.waiting || active.stale) return;
            active.preview = null;
            active.blocked = false;
            byId("wiz-review").replaceChildren();
            stage(active, false);
        });
        dialog.addEventListener("cancel", event => {
            event.preventDefault();
            exitWizard();
        });
        dialog.addEventListener("close", () => {
            if (!dialog.open && active) exitWizard();
        });
        document.addEventListener("edid-workspace-input", update);
        document.addEventListener("edid-workspace-change", update);
        update();
    });
    window.WIZARDS = registry;
    window.launchWizard = launchWizard;
    window.registerWizard = registerWizard;
    window.exitWizard = exitWizard;
})();
