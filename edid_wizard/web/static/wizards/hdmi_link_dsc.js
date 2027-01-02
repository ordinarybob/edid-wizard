/* Guided probing task: tune HDMI FRL/TMDS link bandwidth and DSC 1.2 compression. */
(() => {
    "use strict";

    const FRL_LABELS = [
        [0, "0 — Off (TMDS only)"],
        [1, "1 — 9 Gbit/s (3 lanes × 3 Gbps)"],
        [2, "2 — 18 Gbit/s (3 lanes × 6 Gbps)"],
        [3, "3 — 24 Gbit/s (4 lanes × 6 Gbps)"],
        [4, "4 — 32 Gbit/s (4 lanes × 8 Gbps)"],
        [5, "5 — 40 Gbit/s (4 lanes × 10 Gbps)"],
        [6, "6 — 48 Gbit/s (4 lanes × 12 Gbps)"],
        [7, "7 — 64 Gbit/s (HDMI 2.2)"],
        [8, "8 — 80 Gbit/s (HDMI 2.2)"],
        [9, "9 — 96 Gbit/s (HDMI 2.2)"],
    ];
    const DSC_SLICE_LABELS = [
        [0, "0 — Unspecified"],
        [1, "1 — 1 slice @ 340 MHz"],
        [2, "2 — 2 slices @ 340 MHz"],
        [3, "3 — 4 slices @ 340 MHz"],
        [4, "4 — 8 slices @ 340 MHz"],
        [5, "5 — 8 slices @ 400 MHz"],
        [6, "6 — 12 slices @ 400 MHz"],
        [7, "7 — 16 slices @ 400 MHz"],
    ];
    const BASE_TMDS_OPTIONS = [
        [0, "0 — Unspecified / off"],
        [345, "345 MHz"],
        [450, "450 MHz"],
        [600, "600 MHz"],
    ];

    function isForumRow(row) {
        const payload = typeof row?.payload === "string" ? row.payload.toLowerCase() : "";
        return Boolean(row?.decoded && row.decoded.max_frl_rate !== undefined)
            || (row?.tag === 3 && payload.startsWith("d85dc4"))
            || (row?.tag === 7 && payload.startsWith("79"));
    }

    function resolveHdmiTarget(doc, ui) {
        const vendors = ui.findVendorTargets(doc);
        if (vendors.forum) {
            return {forumMatch: vendors.forum, legacyMatch: vendors.legacy, forumTooNew: vendors.forumTooNew};
        }
        const groups = ui.ctaGroups(doc);
        const legacyMatch = vendors.legacies.find(item => {
            const grp = groups.find(g =>
                g.extension === item.target.extension && g.collection === item.target.collection
            );
            return grp && !(grp.rows || []).some(isForumRow);
        }) || null;
        return {forumMatch: null, legacyMatch, forumTooNew: vendors.forumTooNew};
    }

    function isValidForumTmds(val) {
        return Number.isInteger(val) && (val === 0 || (val >= 345 && val <= 600 && val % 5 === 0));
    }

    function frlOptions(ceiling) {
        const limit = Math.max(6, Number(ceiling || 0));
        return FRL_LABELS.filter(([code]) => code <= limit);
    }

    function tmdsOptions(storedValue, selectedValue) {
        const list = BASE_TMDS_OPTIONS.slice();
        const addOpt = (val, suffix) => {
            if (val > 0 && !list.some(([code]) => code === val)) {
                list.push([val, `${val} MHz${suffix}`]);
            }
        };
        if (storedValue > 0) {
            addOpt(storedValue, isValidForumTmds(storedValue) ? " (current)" : " (current — unassigned)");
        }
        if (selectedValue > 0 && isValidForumTmds(selectedValue)) {
            addOpt(selectedValue, "");
        }
        list.sort((a, b) => a[0] - b[0]);
        return list;
    }

    function frlName(code) {
        const entry = FRL_LABELS.find(([v]) => v === Number(code || 0));
        return entry ? entry[1] : `Selector ${code}`;
    }

    function sliceName(code) {
        const entry = DSC_SLICE_LABELS.find(([v]) => v === Number(code || 0));
        return entry ? entry[1] : `Selector ${code}`;
    }

    window.registerWizard({
        id: "hdmi-link-dsc",
        title: "HDMI link & DSC tuning",
        reviewTitle: "HDMI link and DSC settings",
        description: "Force DSC compression, cap FRL/TMDS bandwidth for flaky cables, or probe link rates.",
        checkEligibility(doc, ui) {
            const {forumMatch, legacyMatch, forumTooNew} = resolveHdmiTarget(doc, ui);
            if (forumMatch || legacyMatch) return "";
            if (forumTooNew) {
                return "HDMI Forum v2+ cannot be edited in place. Inspect or replace it in Expert → Extensions.";
            }
            return "Requires an HDMI VSDB or editable HDMI Forum v1 block in an editable CTA extension.";
        },
        build({root, doc, ui, prefill}) {
            const {
                add, group, button, numeric, read, select, check, visible,
                findVendorTargets, withCtaTarget, defaultDscParams,
            } = ui;
            const p = prefill && typeof prefill === "object" ? prefill : {};
            const {forumMatch, legacyMatch, forumTooNew} = resolveHdmiTarget(doc, ui);
            const forum = forumMatch?.decoded || null;
            if (!legacyMatch && !forumMatch) {
                add(
                    root,
                    "p",
                    forumTooNew
                        ? "HDMI Forum v2+ cannot be edited in place. Inspect or replace it in Expert → Extensions."
                        : "No HDMI VSDB or editable HDMI Forum v1 block was found in an editable CTA extension.",
                    "wiz-warning",
                );
                if (ui.jumpToExpert) {
                    const row = add(root, "div", null, "wiz-chips");
                    button(row, "Open Expert → Extensions", () => ui.jumpToExpert("extensions"));
                }
                return null;
            }

            const currentBox = group(root, "Current HDMI link settings");
            if (forum) {
                add(currentBox, "p",
                    `Max FRL: ${frlName(forum.max_frl_rate)} · Max TMDS: ${forum.max_tmds_character_rate_mhz || 0} MHz · ` +
                    `SCDC: ${forum.scdc_present ? "yes" : "no"}`,
                    "wiz-value");
                add(currentBox, "p",
                    forum.dsc_1p2
                        ? `DSC 1.2: enabled · DSC FRL: ${frlName(forum.dsc_frl_rate)} · ` +
                          `Slices: ${sliceName(forum.dsc_max_slices_code || 0)} · ` +
                          `Chunk: ${forum.dsc_max_chunk_kib != null ? forum.dsc_max_chunk_kib + " KiB" : "unset (no chunk byte)"}`
                        : "DSC 1.2: disabled",
                    "wiz-help");
            } else {
                add(currentBox, "p", "No HDMI Forum block yet — applying will add one after the HDMI VSDB.", "wiz-warning-text");
            }

            const presetBox = group(root, "Quick presets",
                "Cap FRL to force DSC compression on borderline cables or adapters, or fall back to HDMI 2.0 TMDS.");
            const presets = add(presetBox, "div", null, "wiz-chips");

            const storedTmds = forum ? Number(forum.max_tmds_character_rate_mhz || 0) : 0;
            const preFrlValid = p.max_frl_rate !== undefined && p.max_frl_rate !== null && p.max_frl_rate !== "" &&
                Number.isInteger(Number(p.max_frl_rate)) &&
                Number(p.max_frl_rate) >= 0 && Number(p.max_frl_rate) <= 9;
            const preMaxFrl = preFrlValid ? Number(p.max_frl_rate) : (forum?.max_frl_rate ?? 0);
            const hasPreTmds = p.max_tmds_character_rate_mhz !== undefined
                && p.max_tmds_character_rate_mhz !== null
                && p.max_tmds_character_rate_mhz !== "";
            const rawPreTmds = hasPreTmds ? Number(p.max_tmds_character_rate_mhz) : NaN;
            const preMaxTmds = isValidForumTmds(rawPreTmds) ? rawPreTmds : storedTmds;
            const preScdc = typeof p.scdc_present === "boolean" ? p.scdc_present : Boolean(forum?.scdc_present);
            const preDscEnable = typeof p.dsc_1p2 === "boolean"
                ? p.dsc_1p2
                : (p.preset === "frl48-dsc" ? true : Boolean(forum?.dsc_1p2));
            const preDscDefaults = preDscEnable && !forum?.dsc_1p2;
            const dscDefs = defaultDscParams(forum);
            const preDscFrlValid = p.dsc_frl_rate !== undefined && p.dsc_frl_rate !== null && p.dsc_frl_rate !== "" &&
                Number.isInteger(Number(p.dsc_frl_rate)) &&
                Number(p.dsc_frl_rate) >= 0 && Number(p.dsc_frl_rate) <= 9;
            const preDscFrl = preDscFrlValid
                ? Number(p.dsc_frl_rate)
                : (preDscDefaults && !(forum?.dsc_frl_rate) && preMaxFrl > 0
                    ? preMaxFrl
                    : (forum?.dsc_frl_rate ?? 0));

            const frlCeiling = Math.max(
                Number(forum?.max_frl_rate || 0),
                Number(forum?.dsc_frl_rate || 0),
                preMaxFrl,
                preDscFrl,
            );
            const sharedFrlOptions = frlOptions(frlCeiling);

            const linkBox = group(root, "Link bandwidth");
            const linkGrid = add(linkBox, "div", null, "wiz-grid");
            const maxFrl = select(linkGrid, "hdmi-max-frl", "Max FRL rate", sharedFrlOptions, {
                value: preMaxFrl,
            });
            const maxTmds = select(linkGrid, "hdmi-max-tmds", "Max TMDS character rate",
                tmdsOptions(storedTmds, preMaxTmds), {
                    value: preMaxTmds,
                });
            const scdc = check(linkBox, "hdmi-scdc", "SCDC present (required above 340 MHz TMDS)", preScdc);

            const dscBox = group(root, "Display Stream Compression (DSC 1.2)");
            const dscEnable = check(dscBox, "hdmi-dsc-enable", "Enable DSC 1.2 compression", preDscEnable);
            const dscGrid = add(dscBox, "div", null, "wiz-grid");
            const dscFrl = select(dscGrid, "hdmi-dsc-frl", "DSC FRL rate", sharedFrlOptions, {
                value: preDscFrl,
            });
            const dscSlices = select(dscGrid, "hdmi-dsc-slices", "DSC max slices", DSC_SLICE_LABELS, {
                value: preDscDefaults ? dscDefs.dsc_max_slices : (forum?.dsc_max_slices_code ?? 0),
            });
            const dscChunk = numeric(dscGrid, "hdmi-dsc-chunk", "DSC max chunk (KiB, 1–64)", {
                min: 0,
                max: 64,
                value: preDscDefaults ? dscDefs.dsc_max_chunk_kb : (forum?.dsc_max_chunk_kib ?? 0),
                tip: "dsc_max_chunk",
                note: "Enter 1–64 KiB. Entering 0 encodes 1 KiB on a 13-byte DSC-enabled HDMI Forum block and leaves an absent chunk byte unset.",
            });
            const dscFlags = add(dscBox, "div", null, "wiz-grid");
            const dsc10 = check(dscFlags, "hdmi-dsc-10bpc", "DSC 10 bpc",
                preDscDefaults ? dscDefs.dsc_10bpc : Boolean(forum?.dsc_10bpc));
            const dsc12 = check(dscFlags, "hdmi-dsc-12bpc", "DSC 12 bpc",
                preDscDefaults ? dscDefs.dsc_12bpc : Boolean(forum?.dsc_12bpc));
            const dsc16 = check(dscFlags, "hdmi-dsc-16bpc", "DSC 16 bpc",
                preDscDefaults ? dscDefs.dsc_16bpc : Boolean(forum?.dsc_16bpc));
            const dsc420 = check(dscFlags, "hdmi-dsc-420", "DSC Native 4:2:0",
                preDscDefaults ? dscDefs.dsc_native_420 : Boolean(forum?.dsc_native_420));
            const dscAllBpp = check(dscFlags, "hdmi-dsc-all-bpp", "DSC All bpp",
                preDscDefaults ? dscDefs.dsc_all_bpp : Boolean(forum?.dsc_all_bpp));

            function ensureDscDefaults() {
                if (Number(dscSlices.value) === 0) dscSlices.value = String(dscDefs.dsc_max_slices);
                const chunkText = dscChunk.value.trim();
                const chunkNum = chunkText === "" ? 0 : Number(chunkText);
                if (!Number.isFinite(chunkNum) || chunkNum === 0) {
                    dscChunk.value = String(dscDefs.dsc_max_chunk_kb);
                }
                if (!dsc10.checked && !dsc12.checked && !dsc16.checked) {
                    dsc10.checked = dscDefs.dsc_10bpc;
                    dsc12.checked = dscDefs.dsc_12bpc;
                    dsc16.checked = dscDefs.dsc_16bpc;
                }
            }

            function syncDscVisibility() {
                const on = dscEnable.checked;
                for (const ctrl of [dscFrl, dscSlices, dscChunk, dsc10, dsc12, dsc16, dsc420, dscAllBpp]) {
                    visible(ctrl, on);
                }
            }

            let matchDscBtn = null;
            function syncMatchDscState() {
                if (!matchDscBtn) return;
                const noFrl = !(Number(maxFrl.value) > 0);
                matchDscBtn.disabled = noFrl;
                matchDscBtn.title = noFrl
                    ? "Select a nonzero Max FRL rate first — DSC 1.2 over HDMI requires FRL."
                    : "";
            }

            function triggerPreview() {
                syncDscVisibility();
                syncMatchDscState();
                maxFrl.dispatchEvent(new Event("change", {bubbles: true}));
                ui.requestLivePreview?.();
            }

            function applyForceDsc(frlCode) {
                maxFrl.value = String(frlCode);
                maxTmds.value = "600";
                dscEnable.checked = true;
                dscFrl.value = String(frlCode);
                scdc.checked = true;
                ensureDscDefaults();
                triggerPreview();
            }

            button(presets, "Force DSC 24 Gbit/s (FRL 3)", () => applyForceDsc(3));
            button(presets, "Force DSC 18 Gbit/s (FRL 2)", () => applyForceDsc(2));
            matchDscBtn = button(presets, "Match DSC rate to Max FRL", () => {
                const currentFrl = Number(maxFrl.value);
                if (!(currentFrl > 0)) return;
                dscEnable.checked = true;
                dscFrl.value = String(currentFrl);
                scdc.checked = true;
                if (currentFrl >= 2 && Number(maxTmds.value) < 600) {
                    maxTmds.value = "600";
                } else if (currentFrl === 1 && Number(maxTmds.value) < 345) {
                    maxTmds.value = "345";
                }
                ensureDscDefaults();
                triggerPreview();
            });
            button(presets, "HDMI 2.0 TMDS only (600 MHz)", () => {
                maxFrl.value = "0";
                maxTmds.value = "600";
                scdc.checked = true;
                dscEnable.checked = false;
                triggerPreview();
            });

            maxFrl.addEventListener("change", syncMatchDscState);
            dscEnable.addEventListener("change", () => {
                if (dscEnable.checked) {
                    ensureDscDefaults();
                    if (Number(dscFrl.value) === 0 && Number(maxFrl.value) > 0) {
                        dscFrl.value = maxFrl.value;
                    }
                }
                syncDscVisibility();
            });
            syncDscVisibility();
            syncMatchDscState();

            return {
                collect() {
                    const params = {
                        max_frl_rate: Number(maxFrl.value),
                        scdc_present: scdc.checked,
                        dsc_1p2: dscEnable.checked,
                    };
                    const selectedTmds = Number(maxTmds.value);
                    if (selectedTmds !== storedTmds && isValidForumTmds(selectedTmds)) {
                        params.max_tmds_character_rate_mhz = selectedTmds;
                    }
                    if (dscEnable.checked) {
                        params.dsc_frl_rate = Number(dscFrl.value);
                        params.dsc_max_slices = Number(dscSlices.value);
                        params.dsc_max_chunk_kb = read(dscChunk);
                        params.dsc_10bpc = dsc10.checked;
                        params.dsc_12bpc = dsc12.checked;
                        params.dsc_16bpc = dsc16.checked;
                        params.dsc_native_420 = dsc420.checked;
                        params.dsc_all_bpp = dscAllBpp.checked;
                    }
                    const steps = [];
                    if (!forumMatch) {
                        steps.push(withCtaTarget({type: "add_hdmi_forum", params: {cru_defaults: false}}, legacyMatch.target));
                        steps.push(withCtaTarget({type: "set_hdmi_forum_features", params}, legacyMatch.target));
                    } else {
                        steps.push(withCtaTarget({type: "set_hdmi_forum_features", params}, forumMatch));
                    }
                    return steps;
                },
                summarize(parent, result) {
                    const afterVendors = findVendorTargets(result);
                    const afterMatch = forumMatch
                        ? afterVendors.forums.find(m =>
                            m.target.extension === forumMatch.target.extension
                            && m.target.collection === forumMatch.target.collection
                            && m.record_index === forumMatch.record_index) || afterVendors.forum
                        : afterVendors.forums.find(m =>
                            m.target.extension === legacyMatch.target.extension
                            && m.target.collection === legacyMatch.target.collection) || afterVendors.forum;
                    const after = afterMatch?.decoded || null;
                    if (!after) {
                        add(parent, "p", "HDMI Forum block could not be verified in the review.", "wiz-warning");
                        return;
                    }
                    add(parent, "strong",
                        `Max FRL: ${frlName(after.max_frl_rate)} · TMDS: ${after.max_tmds_character_rate_mhz || 0} MHz · ` +
                        `SCDC: ${after.scdc_present ? "yes" : "no"}`);
                    if (after.dsc_1p2) {
                        const flags = [
                            after.dsc_10bpc ? "10 bpc" : null,
                            after.dsc_12bpc ? "12 bpc" : null,
                            after.dsc_16bpc ? "16 bpc" : null,
                            after.dsc_native_420 ? "Native 4:2:0" : null,
                            after.dsc_all_bpp ? "All bpp" : null,
                        ].filter(Boolean);
                        add(parent, "p",
                            `DSC 1.2 enabled · DSC FRL: ${frlName(after.dsc_frl_rate)} · ` +
                            `Slices: ${sliceName(after.dsc_max_slices_code || 0)} · ` +
                            `Chunk: ${after.dsc_max_chunk_kib != null ? after.dsc_max_chunk_kib + " KiB" : "unset (no chunk byte)"}` +
                            (flags.length ? ` · ${flags.join(", ")}` : ""));
                    } else {
                        add(parent, "p", "DSC 1.2 disabled.");
                    }
                },
            };
        },
    });
})();
