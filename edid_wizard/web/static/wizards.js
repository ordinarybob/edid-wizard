/* Guided edits share the workspace's signed source, typed plans and review. */
(() => {
    "use strict";

    const registry = Object.create(null);
    const byId = id => document.getElementById(id);
    const workspace = () => window.EDIDWIZ.workspace;
    const WHOLE_DOC_LIMITS = Object.freeze({
        cap_refresh: "cap_refresh",
    });
    const LIVE_DEBOUNCE_MS = 350;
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
        if (opts.exclusiveMin !== undefined) el.dataset.exclusiveMin = String(opts.exclusiveMin);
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
        const text = input.value.trim();
        const label = input.labels?.[0]?.textContent || input.name;
        if (input.validity?.badInput) invalid(input, "Enter a valid number for " + label + ".");
        if (!text) {
            if (!input.required) return undefined;
            invalid(input, "Enter a value for " + label + ".");
        }
        const integer = input.step !== "any";
        const pattern = integer ? /^-?\d+$/ : /^-?(?:\d+(?:\.\d+)?|\.\d+)(?:[Ee][+-]?\d+)?$/;
        const value = Number(text);
        if (!pattern.test(text) || !Number.isFinite(value) || (integer && !Number.isSafeInteger(value))) {
            invalid(input, "Enter a " + (integer ? "whole number" : "number") + " for " + label + ".");
        }
        if (input.dataset.exclusiveMin !== undefined && input.dataset.exclusiveMin !== ""
            && !(value > Number(input.dataset.exclusiveMin))) {
            invalid(input, label + " must be greater than " + input.dataset.exclusiveMin + ".");
        }
        if (input.min !== "" && value < Number(input.min)) {
            invalid(input, label + " must be at least " + input.min + ".");
        }
        if (input.max !== "" && value > Number(input.max)) {
            invalid(input, label + " cannot exceed " + input.max + ".");
        }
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

    function makeCtaTarget(section) {
        const target = {extension: section.extension};
        if (section.collection !== undefined) target.collection = section.collection;
        return target;
    }

    function ctaGroups(doc) {
        const groups = [];
        for (const ext of doc?.extensions || []) {
            if (ext.error || !ext.decoded) continue;
            const {index, decoded} = ext;
            if (ext.tag === 2 && decoded.revision === 3) {
                groups.push({
                    extension: index,
                    label: "CTA block " + index,
                    rows: decoded.records || [],
                    free: ext.free,
                });
            } else if (ext.tag === 0x70 && !ext.version_issue) {
                for (const row of (ext.records || []).filter(r => r.tag === 0x81 && r.revision === 0)) {
                    const rows = (decoded.nested_cta_records || []).filter(r => r.record_index === row.index);
                    const label = "DisplayID block " + index + " · CTA collection " + (row.index + 1);
                    groups.push({extension: index, collection: row.index, label, rows, free: ext.free});
                }
            }
        }
        return groups;
    }

    function displayIdMajor(ext) {
        if (ext?.decoded?.version_major != null) return ext.decoded.version_major;
        if (typeof ext?.raw === "string" && ext.raw.length >= 4) {
            const ver = parseInt(ext.raw.slice(2, 4), 16);
            if (Number.isFinite(ver)) return ver >> 4;
        }
        return null;
    }

    function displayIdExtensions(doc, opts = null) {
        const major = opts?.major;
        const results = [];
        for (const ext of doc?.extensions || []) {
            if (ext.tag !== 0x70 || ext.error || ext.version_issue || !ext.decoded) continue;
            if (major != null && displayIdMajor(ext) !== major) continue;
            results.push(ext);
        }
        return results;
    }

    function displayIdInterfaces(decoded) {
        if (!decoded) return [];
        if (Array.isArray(decoded.interfaces) && decoded.interfaces.length) return decoded.interfaces;
        return decoded.interface_features ? [decoded.interface_features] : [];
    }

    function scanCtaBlocks(doc) {
        const entries = [];
        for (const section of ctaGroups(doc)) {
            const target = makeCtaTarget(section);
            const rows = section.rows || [];
            for (let index = 0; index < rows.length; index++) {
                const row = rows[index];
                entries.push({
                    section,
                    row,
                    decoded: row?.decoded ?? null,
                    record_index: index,
                    target,
                });
            }
        }
        return entries;
    }

    function findVendorTargets(doc) {
        const groups = ctaGroups(doc);
        const firstCta = groups.length ? makeCtaTarget(groups[0]) : null;
        const forums = [];
        const legacies = [];
        const freesyncs = [];
        let forumTooNew = false;
        let freesyncTooNew = false;

        for (const section of groups) {
            const target = makeCtaTarget(section);
            const rows = section.rows || [];
            const secForumEditable = [];
            const secLegacyEditable = [];
            const secFreesyncEditable = [];
            let secForumCount = 0;
            let secLegacyCount = 0;
            let secFreesyncCount = 0;

            for (let index = 0; index < rows.length; index++) {
                const row = rows[index];
                const d = row?.decoded;
                const payload = typeof row?.payload === "string" ? row.payload.toLowerCase() : "";

                const isForumDecoded = Boolean(d && d.max_frl_rate !== undefined);
                const isForumRaw = (row?.tag === 3 && payload.startsWith("d85dc4"))
                    || (row?.tag === 7 && payload.startsWith("79"));
                if (isForumDecoded || isForumRaw) {
                    secForumCount++;
                    if (isForumDecoded) {
                        if (d.version == null || d.version === 1) {
                            secForumEditable.push({decoded: d, target, record_index: index, ambiguous: false});
                        } else {
                            forumTooNew = true;
                        }
                    }
                }

                const isLegacyDecoded = Boolean(d && (
                    d.source_physical_address !== undefined
                    || d.physical_address !== undefined
                    || d.max_tmds_clock_mhz !== undefined
                ));
                const isLegacyRaw = row?.tag === 3 && payload.startsWith("030c00");
                if (isLegacyDecoded || isLegacyRaw) {
                    secLegacyCount++;
                    if (isLegacyDecoded) {
                        secLegacyEditable.push({decoded: d, target, record_index: index, ambiguous: false});
                    }
                }

                const isFsDecoded = Boolean(d && (
                    d.freesync_supported !== undefined || d.min_refresh_rate_hz !== undefined
                ));
                const isFsRaw = row?.tag === 3 && payload.startsWith("1a0000");
                if (isFsDecoded || isFsRaw) {
                    secFreesyncCount++;
                    if (isFsDecoded) {
                        const bytes = payload.length / 2;
                        if (d.version == null || d.version <= 3) {
                            secFreesyncEditable.push({
                                decoded: d,
                                target,
                                record_index: index,
                                ambiguous: false,
                                oversized: Boolean(d.freesync_supported && bytes > 21),
                            });
                        } else {
                            freesyncTooNew = true;
                        }
                    }
                }
            }

            if (secForumCount > 1) {
                for (const item of secForumEditable) item.ambiguous = true;
            }
            if (secLegacyCount > 1) {
                for (const item of secLegacyEditable) item.ambiguous = true;
            }
            if (secFreesyncCount > 1) {
                for (const item of secFreesyncEditable) item.ambiguous = true;
            }
            forums.push(...secForumEditable);
            legacies.push(...secLegacyEditable);
            freesyncs.push(...secFreesyncEditable);
        }

        return {
            forum: forums[0] || null,
            forums,
            forumTooNew,
            legacy: legacies[0] || null,
            legacies,
            freesync: freesyncs[0] || null,
            freesyncs,
            freesyncTooNew,
            firstCta,
        };
    }

    function withCtaTarget(op, target, recordIndex) {
        const loc = target?.extension !== undefined ? target : target?.target;
        if (loc?.extension !== undefined) op.extension = loc.extension;
        if (loc?.collection !== undefined) op.collection = loc.collection;
        const resolvedIndex = recordIndex !== undefined
            ? recordIndex
            : (target?.ambiguous && Number.isInteger(target?.record_index) ? target.record_index : undefined);
        if (Number.isInteger(resolvedIndex)) {
            if (!op.params || typeof op.params !== "object") op.params = {};
            op.params.record_index = resolvedIndex;
        }
        return op;
    }

    function preferredTiming(doc) {
        const dtd = doc?.base?.detailed_timings?.[0];
        if (dtd) {
            return {
                width: dtd.h_active,
                height: dtd.frame_v_active ?? dtd.v_active,
                hz: dtd.refresh_rate,
                dtd,
            };
        }
        const first = doc?.modes?.[0]?.signal;
        if (first) {
            return {
                width: first.width,
                height: first.height,
                hz: first.rate ?? first.hz ?? 60,
                dtd: null,
            };
        }
        return {width: 1920, height: 1080, hz: 60, dtd: null};
    }

    function peakRefresh(doc) {
        const modes = Array.isArray(doc?.modes) ? doc.modes : [];
        return modes.reduce((max, row) => Math.max(max, Number(row?.signal?.ceiling_hz || 0)), 0);
    }

    function estimateRangeUpdates(range, revision, width, height, targetHz) {
        if (!range) return null;
        const cap = revision === 4 ? 510 : 255;
        const updates = {};
        const wantedV = Math.min(cap, Math.ceil(targetHz));
        if (wantedV > range.max_v_rate_hz) updates.max_v_rate_hz = wantedV;

        const estH = Math.min(cap, Math.ceil((height * targetHz * 1.08) / 1000));
        if (estH > range.max_h_rate_khz) updates.max_h_rate_khz = estH;

        const estClockMhz = Math.min(2550, Math.ceil(((width + 160) * height * targetHz * 1.08) / 1e7) * 10);
        if (estClockMhz > range.max_pixel_clock_mhz) updates.max_pixel_clock_mhz = estClockMhz;

        return Object.keys(updates).length ? updates : null;
    }

    function defaultDscParams(forum) {
        const hasAnyBpc = Boolean(forum?.dsc_10bpc || forum?.dsc_12bpc || forum?.dsc_16bpc);
        const currentSlices = Number(forum?.dsc_max_slices_code || 0);
        const currentChunk = forum?.dsc_max_chunk_kib != null ? Number(forum.dsc_max_chunk_kib) : 0;
        return {
            dsc_max_slices: currentSlices > 0 ? currentSlices : 4,
            dsc_max_chunk_kb: currentChunk > 0 ? currentChunk : 8,
            dsc_10bpc: hasAnyBpc ? Boolean(forum?.dsc_10bpc) : true,
            dsc_12bpc: hasAnyBpc ? Boolean(forum?.dsc_12bpc) : true,
            dsc_16bpc: Boolean(forum?.dsc_16bpc),
            dsc_native_420: Boolean(forum?.dsc_native_420),
            dsc_all_bpp: Boolean(forum?.dsc_all_bpp),
        };
    }

    function limitRestrictions(doc) {
        return window.EDIDWIZ?.limitRestrictions?.(doc) || {
            cap_refresh: "",
            set_vrr_goal: "",
            limit_color_depth: "",
        };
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

    function jumpToExpert(target) {
        if (active?.committing) return;
        if (active) finishClose(active, {restoreFocus: false});
        window.EDIDWIZ.workspace?.jumpToTarget?.(target);
    }

    function switchWizard(id) {
        if (active?.committing) return;
        launchWizard(id);
    }

    function requestLivePreview(opts = {}) {
        const session = active;
        if (!session || session.committing || session.stale) return;
        const allowModal = Boolean(opts?.modal);
        if (!session.ready) {
            if (session.mode === "inline" || allowModal) {
                session.pendingLivePreview = true;
            }
            return;
        }
        if (!session.form) return;
        if (session.mode === "modal") {
            if (session.inReviewStage) return;
            session.dirty = true;
            session.form?.probe?.clear();
            setError(session);
            session.liveError = null;
            if (!allowModal) {
                const wizLive = byId("wiz-live");
                if (wizLive) {
                    wizLive.replaceChildren();
                    wizLive.hidden = true;
                }
                return;
            }
            runLivePreview(session);
            return;
        }
        session.dirty = true;
        session.form?.probe?.clear();
        setError(session);
        session.preview = null;
        session.previewKey = null;
        session.consent = null;
        session.blocked = false;
        syncActions(session);
        runLivePreview(session);
    }

    const tools = Object.freeze({
        node, add, group, button, visible, numeric, invalid, read, select, check, list,
        ctaGroups, displayIdExtensions, displayIdInterfaces, scanCtaBlocks, findVendorTargets,
        withCtaTarget, preferredTiming, peakRefresh, estimateRangeUpdates, defaultDscParams,
        limitRestrictions, unresolvedReason, adaptiveRefresh, jumpToExpert, switchWizard,
        requestLivePreview,
        get isModal() {
            return Boolean(active && active.mode === "modal");
        },
    });

    function sessionTools(session) {
        return Object.freeze({
            node, add, group, button, visible, numeric, invalid, read, select, check, list,
            ctaGroups, displayIdExtensions, displayIdInterfaces, scanCtaBlocks, findVendorTargets,
            withCtaTarget, preferredTiming, peakRefresh, estimateRangeUpdates, defaultDscParams,
            limitRestrictions, unresolvedReason, adaptiveRefresh, jumpToExpert, switchWizard,
            requestLivePreview,
            isModal: session.mode === "modal",
        });
    }

    function registerWizard(spec) {
        if (!spec?.id || !spec.title || typeof spec.build !== "function" || registry[spec.id]) {
            throw new Error("Invalid or duplicate guided edit");
        }
        registry[spec.id] = Object.freeze(spec);
    }

    function isRecoveryBusy() {
        return Boolean(window.EDIDWIZ.recovery?.busy?.());
    }

    function wantsInline(id) {
        return Boolean(id)
            && document.body.classList.contains("quick-fix-mode")
            && Boolean(byId("guided-inline-panel"));
    }

    function notifyWizardState() {
        document.dispatchEvent(new CustomEvent("edid-wizard-state", {
            detail: {
                id: active?.spec?.id || null,
                mode: active?.mode || null,
            },
        }));
    }

    function unresolvedReason(doc, hasEdits = undefined) {
        const edited = hasEdits === undefined ? Boolean(workspace()?.hasEdits?.()) : Boolean(hasEdits);
        const unresolved = Array.isArray(doc?.unresolved) ? doc.unresolved : [];
        const modes = Array.isArray(doc?.modes) ? doc.modes : [];
        if (!unresolved.length && modes.length) return "";
        const lead = unresolved.length && !modes.length
            ? "No video modes were found in this EDID, and some timings could not be decoded."
            : !modes.length
                ? "No video modes were found in this EDID."
                : "Some timings in this EDID could not be decoded.";
        const next = edited
            ? "Use Reset to restore the original copy, or repair the timings in Expert → Extensions."
            : "Repair or remove the affected records in Expert → Extensions.";
        return lead + " " + next;
    }

    function wizardEligibility(id, doc) {
        if (!doc) return "Read a display or open a file first.";
        const limit = WHOLE_DOC_LIMITS[id];
        if (limit) {
            const unresolvedMsg = unresolvedReason(doc, Boolean(workspace()?.hasEdits?.()));
            if (unresolvedMsg) return unresolvedMsg;
            const restricted = limitRestrictions(doc)[limit];
            if (restricted) return restricted;
        }
        const custom = registry[id]?.checkEligibility?.(doc, tools);
        return typeof custom === "string" ? custom : "";
    }

    function clearLiveTimer(session) {
        if (session?.liveTimer != null) {
            window.clearTimeout(session.liveTimer);
            session.liveTimer = null;
        }
    }

    function sameRevision(session) {
        return active === session && workspace().snapshot()?.revision === session.revision;
    }

    function allowsLiveTrials(spec) {
        return Boolean(
            spec?.allowLiveTrials
            || spec?.preserveOnTrialRefresh
            || spec?.id === "probe-ladder",
        );
    }

    function isTransientRebindLoading(session) {
        return Boolean(
            session
            && active === session
            && allowsLiveTrials(session.spec)
            && !workspace().snapshot()
            && workspace().readyReason?.() === "loading",
        );
    }

    function canPreserveOnRevisionBump(session, snapshot) {
        if (!session || active !== session || !session.ready || session.stale
            || session.committing || session.waiting || session.inReviewStage) {
            return false;
        }
        if (!allowsLiveTrials(session.spec)) return false;
        if (!snapshot || !snapshot.data) return false;
        if (snapshot.data.edid_hex !== session.baseline) return false;
        if (snapshot.original_hex !== session.originalHex) return false;
        const currentConnector = snapshot.origin?.connector || null;
        if (currentConnector !== session.originConnector) return false;
        const selector = byId("connector-select");
        if (session.originConnector && selector && selector.value !== session.originConnector) {
            return false;
        }
        if (workspace().hasPending()) return false;
        return true;
    }

    function syncPreservableRevision(session, snapshot) {
        if (!canPreserveOnRevisionBump(session, snapshot)) return false;
        session.revision = snapshot.revision;
        if (session.preview && session.preview.revision !== snapshot.revision) {
            session.preview = null;
            session.previewKey = null;
            session.consent = null;
            session.blocked = false;
        }
        return true;
    }

    function resyncSessionRevision(session, snapshot) {
        const hadPreview = Boolean(session.preview);
        const hadLivePending = Boolean(session.livePending);
        if (!syncPreservableRevision(session, snapshot)) return false;
        clearLiveTimer(session);
        session.liveSeq++;
        session.livePending = false;
        session.livePendingKey = null;
        syncActions(session);
        if (session.form && (hadPreview || hadLivePending)
            && (session.mode === "inline" || !session.inReviewStage)) {
            scheduleLivePreview(session, {immediate: true});
        }
        return true;
    }

    function formatError(error) {
        const base = error?.message || "This edit could not be completed.";
        const prior = workspace().formatAppliedBeforeError?.(error) || "";
        return [base, prior].filter(Boolean).join(" ");
    }

    let focusingError = false;

    function setError(session, message = "", control) {
        const box = byId(session?.mode === "inline" ? "guided-inline-error" : "wiz-error");
        if (!box) return;
        box.textContent = message;
        box.hidden = !message;
        if (message) {
            focusingError = true;
            try {
                (control || box).focus();
            } finally {
                focusingError = false;
            }
        }
    }

    function syncActions(session) {
        if (!session || active !== session) return;
        const recoveryBusy = isRecoveryBusy();
        const reloading = isTransientRebindLoading(session);
        if (session.mode === "inline") {
            const panel = byId("guided-inline-panel");
            if (panel) panel.setAttribute("aria-busy", String(session.waiting || session.livePending));
            const settingsEl = byId("guided-inline-settings");
            if (settingsEl) settingsEl.inert = session.waiting || session.stale;
            const closeBtn = byId("guided-inline-close");
            if (closeBtn) {
                closeBtn.disabled = !!session.committing;
                closeBtn.title = session.committing ? "Wait for the edit to finish applying." : "";
            }
            const cancelBtn = byId("guided-inline-cancel");
            if (cancelBtn) {
                cancelBtn.disabled = !!session.committing;
                cancelBtn.title = session.committing ? "Wait for the edit to finish applying." : "";
            }
            const applyBtn = byId("guided-inline-apply");
            if (applyBtn) {
                applyBtn.hidden = !session.form;
                applyBtn.textContent = session.consent ? "Keep draft" : "Apply to browser copy";
                const disabled = !session.form || session.waiting || session.stale || session.committing
                    || session.livePending || !session.preview || !!session.blocked || recoveryBusy || reloading;
                applyBtn.disabled = disabled;
                if (!session.form) applyBtn.title = "";
                else if (session.stale) applyBtn.title = "The document changed. Cancel and reopen this task to review the latest copy.";
                else if (reloading) applyBtn.title = "Re-verifying display connection…";
                else if (session.waiting || session.committing) applyBtn.title = "Wait for the current check to finish.";
                else if (session.livePending || session.liveTimer != null) applyBtn.title = "Checking proposed changes…";
                else if (recoveryBusy) applyBtn.title = "Finish the current action before applying edits.";
                else if (session.consent && !session.consent.checked) applyBtn.title = "Check the draft-only box above to enable Keep draft.";
                else if (session.blocked) applyBtn.title = "Resolve the blocking errors below or adjust your settings.";
                else if (!session.preview) applyBtn.title = session.liveError || "Adjust a setting above to preview changes.";
                else applyBtn.title = "";
            }
            const dlBtn = byId("guided-inline-download-draft");
            if (dlBtn) {
                const review = session.preview?.data?.review;
                const showDownload = Boolean(review && !review.valid_export && review.can_draft);
                dlBtn.hidden = !showDownload;
                dlBtn.disabled = !showDownload || session.waiting || session.stale || session.committing
                    || session.livePending || recoveryBusy || reloading || Boolean(session.consent && !session.consent.checked);
                if (!showDownload) dlBtn.title = "";
                else if (session.stale) dlBtn.title = "The document changed. Cancel and reopen this task to review the latest copy.";
                else if (reloading) dlBtn.title = "Re-verifying display connection…";
                else if (session.waiting || session.committing || session.livePending) dlBtn.title = "Wait for the current check to finish.";
                else if (recoveryBusy) dlBtn.title = "Finish the current action before downloading a draft.";
                else if (session.consent && !session.consent.checked) dlBtn.title = "Check the draft-only box above to enable Download offline draft.";
                else dlBtn.title = "Download this draft as an offline binary file without applying it to the browser copy.";
            }
            return;
        }
        const contentEl = byId("wiz-content");
        if (contentEl) contentEl.setAttribute("aria-busy", String(session.waiting));
        const settingsEl = byId("wiz-settings");
        if (settingsEl) settingsEl.inert = session.waiting || session.stale;
        const reviewEl = byId("wiz-review");
        if (reviewEl) reviewEl.inert = session.waiting || session.stale;
        const cancelBtn = byId("wiz-cancel");
        if (cancelBtn) {
            cancelBtn.disabled = !!session.committing;
            cancelBtn.title = session.committing ? "Wait for the edit to finish applying." : "";
        }
        const backBtn = byId("wiz-back");
        if (backBtn) {
            backBtn.disabled = session.waiting || session.stale || !!session.committing || reloading;
            if (session.stale) backBtn.title = "The document changed. Cancel and reopen this task to review the latest copy.";
            else if (reloading) backBtn.title = "Re-verifying display connection…";
            else if (session.waiting || session.committing) backBtn.title = "Wait for the current check to finish.";
            else backBtn.title = "";
        }
        const nextBtn = byId("wiz-next");
        if (nextBtn) {
            nextBtn.disabled = session.waiting || session.stale || !!session.blocked || !!session.committing
                || recoveryBusy || reloading;
            if (session.stale) nextBtn.title = "The document changed. Cancel and reopen this task to review the latest copy.";
            else if (reloading) nextBtn.title = "Re-verifying display connection…";
            else if (session.waiting || session.committing) nextBtn.title = "Wait for the current check to finish.";
            else if (recoveryBusy) nextBtn.title = "Finish the current action before applying edits.";
            else if (session.consent && !session.consent.checked) nextBtn.title = "Check the draft-only box above to enable Keep draft.";
            else if (session.blocked) nextBtn.title = "Resolve the blocking errors below or click Back to adjust your settings.";
            else nextBtn.title = "";
        }
        const dlBtn = byId("wiz-download-draft");
        if (dlBtn) {
            const review = session.inReviewStage ? session.preview?.data?.review : null;
            const showDownload = Boolean(review && !review.valid_export && review.can_draft);
            dlBtn.hidden = !showDownload;
            dlBtn.disabled = !showDownload || session.waiting || session.stale || !!session.committing
                || recoveryBusy || reloading || Boolean(session.consent && !session.consent.checked);
            if (!showDownload) dlBtn.title = "";
            else if (session.stale) dlBtn.title = "The document changed. Cancel and reopen this task to review the latest copy.";
            else if (reloading) dlBtn.title = "Re-verifying display connection…";
            else if (session.waiting || session.committing) dlBtn.title = "Wait for the current check to finish.";
            else if (recoveryBusy) dlBtn.title = "Finish the current action before downloading a draft.";
            else if (session.consent && !session.consent.checked) dlBtn.title = "Check the draft-only box above to enable Download offline draft.";
            else dlBtn.title = "Download this draft as an offline binary file without applying it to the browser copy.";
        }
    }

    function busy(session, message = "") {
        session.waiting = Boolean(message);
        const statusEl = byId(session.mode === "inline" ? "guided-inline-status" : "wiz-status");
        if (statusEl) {
            statusEl.textContent = message;
            statusEl.hidden = !message;
        }
        syncActions(session);
    }

    function fail(session, error) {
        if (active !== session) return;
        clearLiveTimer(session);
        session.liveSeq++;
        session.livePending = false;
        session.livePendingKey = null;
        session.committing = false;
        let control = error?.control;
        let message;
        if (!sameRevision(session)) {
            session.stale = true;
            session.preview = null;
            session.previewKey = null;
            session.consent = null;
            session.form?.probe?.clear();
            control = null;
            message = "The document or pending fields changed. Cancel and reopen this task to review the latest copy.";
        } else {
            message = formatError(error);
        }
        busy(session);
        setError(session, message, control);
    }

    function stage(session, review) {
        session.inReviewStage = Boolean(review);
        const {spec} = session;
        byId("wiz-settings").hidden = review;
        const wizLive = byId("wiz-live");
        if (wizLive) wizLive.hidden = review || !wizLive.childElementCount;
        byId("wiz-review").hidden = !review;
        byId("wiz-stage").hidden = !spec;
        byId("wiz-steps").textContent = review ? "Step 2 of 2" : "Step 1 of 2";
        byId("wiz-progress").value = review ? 2 : 1;
        byId("wiz-title").textContent = review ? "Review " + spec.reviewTitle : spec?.title || "Guided edits";
        byId("wiz-intro").textContent = review
            ? "Apply changes to the browser copy. Export or test on a display separately."
            : spec?.description || "Choose a task for this EDID. Review each edit before applying it.";
        byId("wiz-next").hidden = !spec || !session.form;
        byId("wiz-next").textContent = review ? (session.consent ? "Keep draft" : "Apply changes") : "Review changes";
        byId("wiz-back").hidden = !review;
        byId("wiz-content").scrollTop = 0;
        setError(session);
        busy(session);
        byId("wiz-title").focus({preventScroll: true});
    }

    function clearContainers() {
        for (const id of [
            "wiz-settings", "wiz-live", "wiz-review",
            "guided-inline-settings", "guided-inline-live", "guided-inline-review",
        ]) {
            byId(id)?.replaceChildren();
        }
        const wizLive = byId("wiz-live");
        if (wizLive) wizLive.hidden = true;
        const wizDl = byId("wiz-download-draft");
        if (wizDl) {
            wizDl.hidden = true;
            wizDl.disabled = true;
        }
        const inlineLive = byId("guided-inline-live");
        if (inlineLive) inlineLive.hidden = true;
        const diffWrap = byId("guided-inline-diff-wrap");
        if (diffWrap) {
            diffWrap.hidden = true;
            diffWrap.open = false;
        }
        const inlineDl = byId("guided-inline-download-draft");
        if (inlineDl) {
            inlineDl.hidden = true;
            inlineDl.disabled = true;
        }
    }

    function finishClose(session, {restoreFocus = true, fromNativeClose = false} = {}) {
        if (!session) return;
        clearLiveTimer(session);
        session.liveSeq++;
        const wasActive = active === session;
        if (wasActive) active = null;
        if (session.mode === "inline") {
            const panel = byId("guided-inline-panel");
            if (panel) {
                panel.hidden = true;
                panel.removeAttribute("aria-busy");
            }
            const err = byId("guided-inline-error");
            if (err) { err.textContent = ""; err.hidden = true; }
            const st = byId("guided-inline-status");
            if (st) { st.textContent = ""; st.hidden = true; }
            const settingsEl = byId("guided-inline-settings");
            if (settingsEl) settingsEl.inert = false;
        } else {
            const dialog = byId("wizard-dialog");
            if (!fromNativeClose && dialog?.open) dialog.close();
            const err = byId("wiz-error");
            if (err) { err.textContent = ""; err.hidden = true; }
            const st = byId("wiz-status");
            if (st) { st.textContent = ""; st.hidden = true; }
            const settingsEl = byId("wiz-settings");
            if (settingsEl) settingsEl.inert = false;
            const reviewEl = byId("wiz-review");
            if (reviewEl) reviewEl.inert = false;
        }
        clearContainers();
        if (wasActive) notifyWizardState();
        if (restoreFocus && session.returnTo?.isConnected && !session.returnTo.disabled) {
            const ownerMenu = session.returnTo.closest("details");
            const focusTarget = (ownerMenu && !ownerMenu.open) ? ownerMenu.querySelector("summary") : session.returnTo;
            focusTarget?.focus({preventScroll: true});
        }
    }

    async function confirmDiscard(session) {
        if (session.confirmingDiscard) return false;
        session.confirmingDiscard = true;
        try {
            const choice = await workspace().dialog({
                title: "Discard unsaved task inputs?",
                message: "Your unapplied changes in this task will be lost.",
                actions: [
                    {label: "Keep editing", value: null},
                    {label: "Discard", value: "discard", danger: true},
                ],
            });
            return choice === "discard";
        } catch (_) {
            return false;
        } finally {
            session.confirmingDiscard = false;
        }
    }

    async function closeSession(session, {force = false, restoreFocus = true} = {}) {
        if (!session || active !== session) return true;
        if (session.committing) return false;
        if (!force && session.mode === "inline" && session.dirty && !session.stale) {
            const discard = await confirmDiscard(session);
            if (!discard) return false;
            if (active !== session) return true;
        }
        finishClose(session, {restoreFocus});
        return true;
    }

    function exitWizard(opts = {}) {
        if (!active) return Promise.resolve(true);
        return closeSession(active, opts);
    }

    function closeInlineWizard({force = false} = {}) {
        if (!active || active.mode !== "inline") return Promise.resolve(true);
        return closeSession(active, {force});
    }

    function isPlainObject(value) {
        if (!value || typeof value !== "object" || Array.isArray(value)) return false;
        const proto = Object.getPrototypeOf(value);
        return proto === Object.prototype || proto === null;
    }

    function mountGuardOrBuild(session, root, id, spec, doc, catalog, ws, prefill = null) {
        const limit = WHOLE_DOC_LIMITS[id];
        if (limit) {
            const unresolvedMsg = unresolvedReason(doc, ws.hasEdits());
            if (unresolvedMsg) {
                add(root, "p", unresolvedMsg, "wiz-warning");
                if (doc.unresolved?.length) list(root, doc.unresolved);
                const actions = add(root, "div", null, "wiz-chips");
                button(actions, "Open Expert → Extensions", () => jumpToExpert("extensions"));
                return null;
            }
            const restricted = limitRestrictions(doc)[limit];
            if (restricted) {
                add(root, "p", restricted, "wiz-warning");
                const actions = add(root, "div", null, "wiz-chips");
                button(actions, "Open Expert → Extensions", () => jumpToExpert("extensions"));
                return null;
            }
        }
        return spec.build({root, doc, catalog, ui: sessionTools(session), prefill});
    }

    async function launchWizard(id, prefill = null) {
        if (active?.committing || active?.confirmingDiscard) return;
        const normalizedPrefill = isPlainObject(prefill) ? prefill : null;
        const ws = workspace();
        const spec = id ? registry[id] : null;
        if (id && !spec) {
            ws.notify("This guided edit is unavailable.", "error");
            return;
        }
        if (isRecoveryBusy()) {
            ws.notify("Finish the current action before opening a guided edit.", "warning");
            return;
        }
        const mode = wantsInline(id) ? "inline" : "modal";
        if (active && active.spec?.id === id && active.mode === mode && !active.stale && id && !normalizedPrefill) {
            const titleEl = byId(mode === "inline" ? "guided-inline-title" : "wiz-title");
            titleEl?.focus({preventScroll: true});
            return;
        }
        const activeEl = document.activeElement;
        const insideWizard = Boolean(activeEl?.closest?.("#wizard-dialog, #guided-inline-panel"));
        const priorReturnTo = insideWizard ? (active?.returnTo || null) : null;
        const returnTo = priorReturnTo || activeEl;
        if (active) {
            const keepModalOpen = active.mode === "modal" && mode === "modal";
            if (!keepModalOpen) {
                const closed = await closeSession(active, {restoreFocus: false});
                if (!closed) return;
            } else {
                if (active.dirty && !active.stale) {
                    const discard = await confirmDiscard(active);
                    if (!discard) return;
                }
                if (active) {
                    clearLiveTimer(active);
                    active.liveSeq++;
                    active = null;
                }
            }
        }
        // Opening a modal blurs the focused field. Commit its change event
        // before binding this wizard to a particular document revision.
        if (!priorReturnTo && returnTo?.matches?.("#organizer input, #organizer select")) returnTo.blur();
        const snapshot = ws.snapshot();
        if (!snapshot || !snapshot.data?.document) {
            const dialog = byId("wizard-dialog");
            if (dialog?.open) dialog.close();
            clearContainers();
            notifyWizardState();
            ws.notify("Read a display or open a file first.", "warning");
            return;
        }
        const session = {
            mode,
            spec,
            revision: snapshot.revision,
            returnTo,
            waiting: false,
            stale: false,
            blocked: false,
            dirty: false,
            ready: false,
            committing: false,
            confirmingDiscard: false,
            baseline: null,
            originalHex: snapshot.original_hex ?? null,
            originConnector: snapshot.origin?.connector || null,
            form: null,
            preview: null,
            previewKey: null,
            consent: null,
            liveTimer: null,
            liveSeq: 0,
            livePending: false,
            livePendingKey: null,
            liveError: null,
            pendingLivePreview: false,
            inReviewStage: false,
        };
        active = session;
        clearContainers();
        const dialog = byId("wizard-dialog");
        const inlinePanel = byId("guided-inline-panel");
        const root = byId(mode === "inline" ? "guided-inline-settings" : "wiz-settings");
        if (mode === "inline") {
            if (dialog?.open) dialog.close();
            if (inlinePanel) inlinePanel.hidden = false;
            const titleEl = byId("guided-inline-title");
            if (titleEl) {
                titleEl.textContent = spec.title;
                if (!titleEl.hasAttribute("tabindex")) titleEl.tabIndex = -1;
            }
            const introEl = byId("guided-inline-intro");
            if (introEl) introEl.textContent = spec.description;
            setError(session);
            notifyWizardState();
            titleEl?.focus({preventScroll: true});
            inlinePanel?.scrollIntoView({block: "nearest"});
        } else {
            if (inlinePanel) inlinePanel.hidden = true;
            stage(session, false);
            if (dialog && !dialog.open) dialog.showModal();
            notifyWizardState();
        }
        if (!spec) {
            const choices = add(root, "div", null, "wiz-menu");
            for (const item of Object.values(registry)) {
                const pick = button(choices, "", () => launchWizard(item.id), "wiz-choice");
                add(pick, "strong", item.title);
                add(pick, "span", item.description);
            }
            session.ready = true;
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
            session.form = mountGuardOrBuild(session, root, id, spec, data.document, catalog, ws, normalizedPrefill);
            session.form?.probe?.trigger.addEventListener("click", changeTiming);
            session.blocked = !session.form;
            session.ready = true;
            const hasPrefill = Boolean(normalizedPrefill && Object.keys(normalizedPrefill).length > 0);
            if (mode === "inline") {
                busy(session);
                if (session.form) {
                    if (session.pendingLivePreview || spec.autoPreview || hasPrefill) {
                        runLivePreview(session, {initial: !session.pendingLivePreview});
                    } else {
                        renderLiveHint(session, "Adjust a setting above to preview changes.");
                    }
                }
            } else {
                stage(session, false);
                if (session.form && session.pendingLivePreview) {
                    runLivePreview(session);
                }
            }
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
            const unchanged = new Error("This setting leaves the EDID unchanged. Choose different values or cancel.");
            unchanged.unchanged = true;
            throw unchanged;
        }
        if (doc.unresolved.length) {
            throw new Error("Some timings could not be verified. " + doc.unresolved.join(" ")
                + " Adjust the settings or inspect Expert → Extensions.");
        }
    }

    function renderLiveHint(session, message, {warning = false} = {}) {
        const liveBox = byId(session.mode === "inline" ? "guided-inline-live" : "wiz-live");
        if (liveBox) {
            liveBox.replaceChildren();
            if (message) {
                add(liveBox, "p", message, warning ? "wiz-warning" : "wiz-help");
                liveBox.hidden = false;
            } else {
                liveBox.hidden = true;
            }
        }
        if (session.mode === "inline") {
            const diffWrap = byId("guided-inline-diff-wrap");
            if (diffWrap) {
                diffWrap.hidden = true;
                diffWrap.open = false;
            }
            byId("guided-inline-review")?.replaceChildren();
            const statusEl = byId("guided-inline-status");
            if (statusEl && !session.waiting) {
                statusEl.textContent = "";
                statusEl.hidden = true;
            }
        }
        syncActions(session);
    }

    function populateInlinePreview(session, preview, steps, stepsKey) {
        const {data, overallDiff} = preview;
        const {review, diff} = data;
        const liveBox = byId("guided-inline-live");
        const temp = document.createDocumentFragment();
        const summary = add(temp, "div", null, "wiz-summary");
        session.form.summarize(summary, data.document, steps, data);
        session.preview = preview;
        session.previewKey = stepsKey;
        session.consent = null;
        session.blocked = !review.can_draft;
        if (!review.can_draft) {
            add(temp, "p", "These settings cannot be kept as a draft. See the blocking errors below, or adjust your settings.",
                "wiz-warning");
        } else if (review.replacement_id) {
            add(temp, "p", "The saved original supports this edit. Click Apply to browser copy, then open Review installation to replace the active override.",
                "wiz-warning");
        } else if (review.can_experimental_activate && !review.can_activate && review.can_draft) {
            add(temp, "p", "Experimental hardware settings: click Apply to browser copy, then Test on display (auto-reverts in 15 s if unconfirmed) or Review installation.",
                "wiz-warning");
        } else if (!review.valid_export && review.can_draft) {
            add(temp, "p", "Normal export and display use are blocked. See the blocking errors below, or adjust your settings.",
                "wiz-warning");
            session.consent = check(temp, "draft", "Keep this as a draft only. Normal export and display use are blocked.");
            session.blocked = true;
            session.consent.addEventListener("change", () => {
                session.blocked = !session.consent.checked;
                syncActions(session);
            });
        } else if (!review.can_activate && review.valid_export) {
            add(temp, "p", "File export is available. Click Apply to browser copy, then use Export file, or adjust your settings.",
                "wiz-warning");
        }
        if (liveBox) {
            liveBox.replaceChildren(temp);
            liveBox.hidden = false;
        }
        const reviewBox = byId("guided-inline-review");
        const diffWrap = byId("guided-inline-diff-wrap");
        const ws = workspace();
        if (reviewBox) {
            reviewBox.replaceChildren();
            reviewBox.append(ws.comparison(data, diff));
            if (overallDiff && overallDiff !== diff) {
                const details = add(reviewBox, "details");
                add(details, "summary", "Compare all edits with the original");
                details.append(ws.comparison(null, overallDiff));
            }
        }
        if (diffWrap) {
            diffWrap.hidden = false;
            if (!review.valid_export || !review.can_draft) diffWrap.open = true;
        }
        const statusEl = byId("guided-inline-status");
        if (statusEl && !session.waiting) {
            statusEl.textContent = "";
            statusEl.hidden = true;
        }
        syncActions(session);
    }

    function populateModalLive(session, preview, steps) {
        const liveBox = byId("wiz-live");
        if (!liveBox) return;
        const {data} = preview;
        const {review} = data;
        const temp = document.createDocumentFragment();
        const summary = add(temp, "div", null, "wiz-summary");
        session.form.summarize(summary, data.document, steps, data);
        if (!review.can_draft) {
            add(temp, "p", "These settings cannot be kept as a draft. Click Review changes to inspect the blocking errors.",
                "wiz-warning");
        } else if (review.replacement_id) {
            add(temp, "p", "The saved original supports this edit. Click Review changes to inspect the full comparison.",
                "wiz-warning");
        } else if (review.can_experimental_activate && !review.can_activate && review.can_draft) {
            add(temp, "p", "Experimental hardware settings — click Review changes to inspect the warnings. You can apply and test on display with confirmation.",
                "wiz-warning");
        } else if (!review.valid_export && review.can_draft) {
            add(temp, "p", "Draft only — normal export and display use are blocked. Click Review changes to inspect the blocking errors.",
                "wiz-warning");
        } else if (!review.can_activate && review.valid_export) {
            add(temp, "p", "File export is available. Click Review changes to inspect the full comparison.",
                "wiz-warning");
        }
        liveBox.replaceChildren(temp);
        liveBox.hidden = false;
    }

    function scheduleLivePreview(session, {immediate = false} = {}) {
        if (!session || active !== session || !session.form || session.stale || session.committing) return;
        if (session.mode === "modal" && session.inReviewStage) return;
        clearLiveTimer(session);
        if (immediate) {
            runLivePreview(session);
            return;
        }
        session.liveTimer = window.setTimeout(() => {
            session.liveTimer = null;
            runLivePreview(session);
        }, LIVE_DEBOUNCE_MS);
    }

    async function runLivePreview(session, {initial = false} = {}) {
        clearLiveTimer(session);
        if (!session || active !== session || !session.form || session.stale || session.committing || session.waiting) {
            return;
        }
        if (session.mode === "modal" && session.inReviewStage) return;
        if (!sameRevision(session)) {
            if (isTransientRebindLoading(session)) return;
            if (!syncPreservableRevision(session, workspace().snapshot())) {
                return fail(session, new Error());
            }
        }
        const seq = ++session.liveSeq;
        let steps;
        try {
            steps = session.form.collect();
        } catch (err) {
            if (active !== session || seq !== session.liveSeq) return;
            session.livePending = false;
            session.livePendingKey = null;
            session.preview = null;
            session.previewKey = null;
            session.consent = null;
            session.blocked = false;
            session.liveError = initial ? "Adjust a setting above to preview changes." : err.message;
            renderLiveHint(session, session.liveError);
            return;
        }
        if (!steps.length) {
            session.livePending = false;
            session.livePendingKey = null;
            session.preview = null;
            session.previewKey = null;
            session.consent = null;
            session.blocked = false;
            session.liveError = "Choose at least one change above to preview.";
            renderLiveHint(session, session.liveError);
            return;
        }
        const stepsKey = JSON.stringify(steps);
        if ((session.preview && session.previewKey === stepsKey)
            || (session.livePending && session.livePendingKey === stepsKey)) return;
        session.livePending = true;
        session.livePendingKey = stepsKey;
        session.liveError = null;
        if (session.mode === "inline") {
            const statusEl = byId("guided-inline-status");
            if (statusEl && !session.waiting) {
                statusEl.textContent = "Checking proposed changes…";
                statusEl.hidden = false;
            }
            syncActions(session);
        } else {
            const wizLive = byId("wiz-live");
            if (wizLive) {
                wizLive.replaceChildren();
                add(wizLive, "p", "Checking proposed changes…", "wiz-help");
                wizLive.hidden = false;
            }
        }
        try {
            const preview = await workspace().prepare(steps);
            if (active !== session || seq !== session.liveSeq) return;
            if (!sameRevision(session)) {
                session.livePending = false;
                session.livePendingKey = null;
                if (isTransientRebindLoading(session)) {
                    syncActions(session);
                    return;
                }
                if (syncPreservableRevision(session, workspace().snapshot())) {
                    syncActions(session);
                    if (session.form && (session.mode === "inline" || !session.inReviewStage)) {
                        scheduleLivePreview(session, {immediate: true});
                    }
                    return;
                }
                return fail(session, new Error());
            }
            checkPreview(session, preview);
            session.livePending = false;
            session.livePendingKey = null;
            if (session.mode === "inline") {
                populateInlinePreview(session, preview, steps, stepsKey);
            } else if (!session.inReviewStage) {
                populateModalLive(session, preview, steps);
            }
        } catch (err) {
            if (active !== session || seq !== session.liveSeq) return;
            session.livePending = false;
            session.livePendingKey = null;
            if (!sameRevision(session)) {
                if (isTransientRebindLoading(session)) {
                    syncActions(session);
                    return;
                }
                if (syncPreservableRevision(session, workspace().snapshot())) {
                    syncActions(session);
                    if (session.form && (session.mode === "inline" || !session.inReviewStage)) {
                        scheduleLivePreview(session, {immediate: true});
                    }
                    return;
                }
                return fail(session, new Error());
            }
            session.preview = null;
            session.previewKey = null;
            session.consent = null;
            session.blocked = false;
            if (err?.unchanged) {
                session.liveError = "No changes yet — adjust a setting above.";
                renderLiveHint(session, session.liveError);
            } else {
                const msg = formatError(err);
                session.liveError = msg;
                renderLiveHint(session, msg, {warning: true});
            }
        }
    }

    function showReview(session, preview, steps) {
        const {data, overallDiff} = preview;
        const {review, diff} = data;
        const body = byId("wiz-review");
        body.replaceChildren();
        const summary = add(body, "div", null, "wiz-summary");
        session.form.summarize(summary, data.document, steps, data);
        session.blocked = !review.can_draft;
        session.consent = null;
        if (!review.can_draft) {
            add(body, "p", "These settings cannot be kept as a draft. See the blocking errors below, or click Back to adjust your settings.",
                "wiz-warning");
        } else if (review.replacement_id) {
            add(body, "p", "The saved original supports this edit. Click Apply changes, then open Review installation to replace the active override.",
                "wiz-warning");
        } else if (review.can_experimental_activate && !review.can_activate && review.can_draft) {
            add(body, "p", "Experimental hardware settings: click Apply changes, then Test on display (auto-reverts in 15 s if unconfirmed) or Review installation.",
                "wiz-warning");
        } else if (!review.valid_export && review.can_draft) {
            session.consent = check(body, "draft",
                "Keep this as a draft only. Normal export and display use are blocked.", false,
                {note: "See the blocking errors below, or click Back to adjust your settings."});
            session.blocked = true;
            session.consent.addEventListener("change", () => {
                session.blocked = !session.consent.checked;
                syncActions(session);
            });
        } else if (!review.can_activate && review.valid_export) {
            add(body, "p", "File export is available. Click Apply changes, then use Export file, or click Back to adjust your settings.",
                "wiz-warning");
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
    }

    async function changeTiming(event) {
        const session = active;
        if (!session?.form?.transition || session.waiting || session.committing || session.stale) return;
        if (session.mode === "modal" && session.inReviewStage) return;
        if (!sameRevision(session)) return fail(session, new Error());
        try {
            const calculate = session.form.transition(event);
            if (!calculate) return;
            clearLiveTimer(session);
            session.liveSeq++;
            session.livePending = false;
            session.livePendingKey = null;
            setError(session);
            const [step] = session.form.collect({preview: true});
            busy(session, "Calculating the current timing…");
            const fill = await calculate(step, () => {
                if (!sameRevision(session)) {
                    throw new Error("The timing changed. Adjust the inputs above or click Calculate timing again.");
                }
            }, session.baseline);
            if (!sameRevision(session)) return fail(session, new Error());
            fill();
            busy(session);
            if (event.target?.isConnected) event.target.focus({preventScroll: true});
            if (session.mode === "inline") {
                session.preview = null;
                session.previewKey = null;
                scheduleLivePreview(session, {immediate: true});
            }
        } catch (error) {
            fail(session, error);
        }
    }

    async function advance() {
        const session = active;
        if (!session || session.mode !== "modal" || !session.form
            || session.waiting || session.stale || session.blocked || session.committing || isRecoveryBusy()) return;
        if (!sameRevision(session)) {
            if (isTransientRebindLoading(session)) return;
            if (!syncPreservableRevision(session, workspace().snapshot())) {
                return fail(session, new Error());
            }
        }
        clearLiveTimer(session);
        session.liveSeq++;
        session.livePending = false;
        session.livePendingKey = null;
        setError(session);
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
            if (session.consent && !session.consent.checked) {
                throw new Error("Check the draft-only box above to enable Keep draft.");
            }
            session.committing = true;
            busy(session, "Applying the reviewed edit…");
            await workspace().commit(session.preview);
            const committedId = session.spec.id;
            session.committing = false;
            finishClose(session, {restoreFocus: true});
            document.dispatchEvent(new CustomEvent("edid-wizard-committed", {detail: {id: committedId}}));
        } catch (error) {
            fail(session, error);
        }
    }

    async function applyInline() {
        const session = active;
        if (!session || session.mode !== "inline" || !session.form
            || session.waiting || session.stale || session.committing || isRecoveryBusy()) return;
        if (!sameRevision(session)) {
            if (isTransientRebindLoading(session)) return;
            if (!syncPreservableRevision(session, workspace().snapshot())) {
                return fail(session, new Error());
            }
        }
        clearLiveTimer(session);
        setError(session);
        try {
            const steps = session.form.collect();
            if (!steps.length) throw new Error("Choose at least one change above first.");
            const stepsKey = JSON.stringify(steps);
            let preview = session.preview;
            if (!preview || session.previewKey !== stepsKey) {
                session.liveSeq++;
                session.livePending = false;
                session.livePendingKey = null;
                busy(session, "Checking the proposed EDID…");
                preview = await workspace().prepare(steps);
                if (!sameRevision(session)) return fail(session, new Error());
                checkPreview(session, preview);
                const {review} = preview.data;
                if (!review.can_draft || !review.valid_export) {
                    busy(session);
                    populateInlinePreview(session, preview, steps, stepsKey);
                    return;
                }
                session.preview = preview;
                session.previewKey = stepsKey;
            }
            if (session.consent && !session.consent.checked) {
                setError(session, "Check the draft-only box above to enable Keep draft.", session.consent);
                return;
            }
            if (!preview.data.review.can_draft) {
                setError(session, "Resolve the blocking errors below or adjust your settings.");
                return;
            }
            session.committing = true;
            busy(session, "Applying the reviewed edit…");
            await workspace().commit(preview);
            const committedId = session.spec.id;
            session.committing = false;
            finishClose(session, {restoreFocus: false});
            document.dispatchEvent(new CustomEvent("edid-wizard-committed", {detail: {id: committedId}}));
        } catch (error) {
            fail(session, error);
        }
    }

    async function downloadDraft() {
        const session = active;
        if (!session?.preview || session.waiting || session.stale || session.committing
            || session.livePending || isRecoveryBusy()) return;
        if (!sameRevision(session)) return fail(session, new Error());
        if (session.consent && !session.consent.checked) {
            setError(session, "Check the draft-only box above before downloading an offline draft.", session.consent);
            return;
        }
        if (typeof workspace().exportDraft !== "function") {
            setError(session, "Offline draft export is currently unavailable. Apply as a draft, then use Export file.");
            return;
        }
        setError(session);
        busy(session, "Preparing offline draft download…");
        try {
            await workspace().exportDraft(session.preview);
            if (active !== session) return;
            if (!sameRevision(session)) return fail(session, new Error());
            busy(session);
        } catch (error) {
            fail(session, error);
        }
    }

    function handleSettingsActivity(mode) {
        const session = active;
        if (!session || session.mode !== mode || !session.ready || session.committing || session.stale) return;
        if (mode === "inline" && session.form) {
            try {
                const steps = session.form.collect();
                if (steps.length) {
                    const stepsKey = JSON.stringify(steps);
                    if ((session.preview && session.previewKey === stepsKey)
                        || (session.livePending && session.livePendingKey === stepsKey)) {
                        session.dirty = true;
                        setError(session);
                        return;
                    }
                }
            } catch (_) { /* Let the normal activity path surface validation hints. */ }
        }
        clearLiveTimer(session);
        session.liveSeq++;
        session.livePending = false;
        session.livePendingKey = null;
        session.form?.probe?.clear();
        session.dirty = true;
        if (!focusingError) setError(session);
        if (mode === "inline") {
            session.preview = null;
            session.previewKey = null;
            session.consent = null;
            session.blocked = false;
            session.liveError = null;
            const statusEl = byId("guided-inline-status");
            if (statusEl && !session.waiting) {
                statusEl.textContent = "";
                statusEl.hidden = true;
            }
            scheduleLivePreview(session);
            syncActions(session);
        } else {
            session.liveError = null;
            const wizLive = byId("wiz-live");
            if (wizLive) {
                wizLive.replaceChildren();
                wizLive.hidden = true;
            }
        }
    }

    function update(event) {
        const snapshot = workspace().snapshot();
        const recoveryBusy = isRecoveryBusy();
        const btn = byId("wizards-btn");
        if (btn) {
            btn.disabled = !snapshot || recoveryBusy;
            btn.title = !snapshot
                ? "Read a display or open a file first."
                : recoveryBusy
                    ? "Finish the current action before opening guided edits."
                    : "Open guided edits";
        }
        if (active && !active.committing) {
            if (!snapshot) {
                if (isTransientRebindLoading(active)) {
                    syncActions(active);
                } else if (active.mode === "inline") {
                    finishClose(active, {restoreFocus: false});
                } else if (!sameRevision(active)) {
                    fail(active, new Error());
                }
            } else if (!sameRevision(active)) {
                if (event?.type !== "edid-workspace-input" && resyncSessionRevision(active, snapshot)) {
                    return;
                }
                fail(active, new Error());
            } else {
                syncActions(active);
            }
        }
    }

    document.addEventListener("DOMContentLoaded", () => {
        const dialog = byId("wizard-dialog");
        byId("wizards-btn")?.addEventListener("click", () => launchWizard());
        const wizSettings = byId("wiz-settings");
        if (wizSettings) {
            wizSettings.addEventListener("input", () => handleSettingsActivity("modal"), true);
            wizSettings.addEventListener("change", event => {
                handleSettingsActivity("modal");
                changeTiming(event);
            });
        }
        byId("wiz-next")?.addEventListener("click", advance);
        byId("wiz-download-draft")?.addEventListener("click", downloadDraft);
        byId("wiz-cancel")?.addEventListener("click", () => exitWizard());
        byId("wiz-back")?.addEventListener("click", () => {
            if (!active || active.mode !== "modal" || !active.preview || active.waiting || active.stale) return;
            active.preview = null;
            active.previewKey = null;
            active.consent = null;
            active.blocked = false;
            byId("wiz-review").replaceChildren();
            stage(active, false);
        });
        if (dialog) {
            dialog.addEventListener("cancel", event => {
                event.preventDefault();
                exitWizard();
            });
            dialog.addEventListener("close", () => {
                if (!dialog.open && active?.mode === "modal") finishClose(active, {fromNativeClose: true});
            });
        }
        const inlineSettings = byId("guided-inline-settings");
        if (inlineSettings) {
            inlineSettings.addEventListener("input", () => handleSettingsActivity("inline"), true);
            inlineSettings.addEventListener("change", event => {
                handleSettingsActivity("inline");
                changeTiming(event);
            });
        }
        byId("guided-inline-close")?.addEventListener("click", () => closeInlineWizard());
        byId("guided-inline-cancel")?.addEventListener("click", () => closeInlineWizard());
        byId("guided-inline-apply")?.addEventListener("click", applyInline);
        byId("guided-inline-download-draft")?.addEventListener("click", downloadDraft);
        document.addEventListener("keydown", event => {
            if (event.key !== "Escape" || event.defaultPrevented) return;
            if (!active || active.mode !== "inline") return;
            if (document.querySelector("dialog[open]")) return;
            event.preventDefault();
            closeInlineWizard();
        });
        document.addEventListener("edid-workspace-input", update);
        document.addEventListener("edid-workspace-change", update);
        document.addEventListener("edid-guided-change", update);
        document.addEventListener("edid-mode-change", () => {
            if (active?.mode === "inline" && !document.body.classList.contains("quick-fix-mode")) {
                closeInlineWizard({force: true});
            }
        });
        update();
    });
    window.WIZARDS = registry;
    window.WIZARD_ELIGIBILITY = wizardEligibility;
    window.launchWizard = launchWizard;
    window.EDIDWIZ = window.EDIDWIZ || {};
    window.EDIDWIZ.launchWizard = launchWizard;
    window.registerWizard = registerWizard;
    window.exitWizard = exitWizard;
    window.closeInlineWizard = closeInlineWizard;
})();
