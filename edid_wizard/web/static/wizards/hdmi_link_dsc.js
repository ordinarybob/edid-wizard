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

    function scanHdmiBlocks(doc, ctaGroups) {
        let legacy = null;
        let legacyTarget = null;
        let forum = null;
        let forumTarget = null;
        for (const group of ctaGroups(doc)) {
            for (const row of group.rows) {
                const d = row?.decoded;
                if (!d) continue;
                if (!forum && d.max_frl_rate !== undefined) {
                    forum = d;
                    forumTarget = {extension: group.extension, collection: group.collection};
                }
                if (!legacy && (d.physical_address !== undefined || d.max_tmds_clock_mhz !== undefined)) {
                    legacy = d;
                    legacyTarget = {extension: group.extension, collection: group.collection};
                }
            }
        }
        return {legacy, legacyTarget, forum, forumTarget};
    }

    function withCtaTarget(op, target) {
        if (target?.extension !== undefined) op.extension = target.extension;
        if (target?.collection !== undefined) op.collection = target.collection;
        return op;
    }

    function frlOptions(currentValue) {
        const limit = Math.max(6, Number(currentValue || 0));
        return FRL_LABELS.filter(([code]) => code <= limit);
    }

    function tmdsOptions(currentValue) {
        const val = Number(currentValue || 0);
        const list = BASE_TMDS_OPTIONS.slice();
        if (val > 0 && !list.some(([code]) => code === val)) {
            list.push([val, `${val} MHz (current)`]);
            list.sort((a, b) => a[0] - b[0]);
        }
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
        checkEligibility(doc) {
            for (const ext of doc?.extensions || []) {
                if (ext.error || !ext.decoded) continue;
                const rows = ext.tag === 2 && ext.decoded.revision === 3
                    ? (ext.decoded.records || [])
                    : ext.tag === 0x70
                        ? (ext.decoded.nested_cta_records || [])
                        : [];
                for (const row of rows) {
                    const d = row?.decoded;
                    if (!d) continue;
                    if (d.max_frl_rate !== undefined || d.physical_address !== undefined || d.max_tmds_clock_mhz !== undefined) {
                        return "";
                    }
                }
            }
            return "Requires an HDMI VSDB or HDMI Forum block in an editable CTA extension.";
        },
        build({root, doc, ui}) {
            const {add, group, button, numeric, read, select, check, ctaGroups, visible} = ui;
            const {legacy, legacyTarget, forum, forumTarget} = scanHdmiBlocks(doc, ctaGroups);
            if (!legacy && !forum) {
                add(root, "p", "No HDMI VSDB or HDMI Forum block was found in an editable CTA extension.", "wiz-warning");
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
                          `Chunk: ${forum.dsc_max_chunk_kib != null ? forum.dsc_max_chunk_kib + " KiB" : "unspecified"}`
                        : "DSC 1.2: disabled",
                    "wiz-help");
            } else {
                add(currentBox, "p", "No HDMI Forum block yet — applying will add one after the HDMI VSDB.", "wiz-warning-text");
            }

            const presetBox = group(root, "Quick presets",
                "Cap FRL to force DSC compression on borderline cables or adapters, or fall back to HDMI 2.0 TMDS.");
            const presets = add(presetBox, "div", null, "wiz-chips");

            const linkBox = group(root, "Link bandwidth");
            const linkGrid = add(linkBox, "div", null, "wiz-grid");
            const maxFrl = select(linkGrid, "hdmi-max-frl", "Max FRL rate", frlOptions(forum?.max_frl_rate), {
                value: forum?.max_frl_rate ?? 0,
            });
            const maxTmds = select(linkGrid, "hdmi-max-tmds", "Max TMDS character rate", tmdsOptions(forum?.max_tmds_character_rate_mhz), {
                value: forum?.max_tmds_character_rate_mhz ?? 0,
            });
            const scdc = check(linkBox, "hdmi-scdc", "SCDC present (required above 340 MHz TMDS)", Boolean(forum?.scdc_present));

            const dscBox = group(root, "Display Stream Compression (DSC 1.2)");
            const dscEnable = check(dscBox, "hdmi-dsc-enable", "Enable DSC 1.2 compression", Boolean(forum?.dsc_1p2));
            const dscGrid = add(dscBox, "div", null, "wiz-grid");
            const dscFrl = select(dscGrid, "hdmi-dsc-frl", "DSC FRL rate", frlOptions(forum?.dsc_frl_rate), {
                value: forum?.dsc_frl_rate ?? 0,
            });
            const dscSlices = select(dscGrid, "hdmi-dsc-slices", "DSC max slices", DSC_SLICE_LABELS, {
                value: forum?.dsc_max_slices_code ?? 0,
            });
            const dscChunk = numeric(dscGrid, "hdmi-dsc-chunk", "DSC max chunk (KiB, 0 = unspecified)", {
                min: 0,
                max: 64,
                value: forum?.dsc_max_chunk_kib ?? 0,
            });
            const dscFlags = add(dscBox, "div", null, "wiz-grid");
            const dsc10 = check(dscFlags, "hdmi-dsc-10bpc", "DSC 10 bpc", Boolean(forum?.dsc_10bpc));
            const dsc12 = check(dscFlags, "hdmi-dsc-12bpc", "DSC 12 bpc", Boolean(forum?.dsc_12bpc));
            const dsc16 = check(dscFlags, "hdmi-dsc-16bpc", "DSC 16 bpc", Boolean(forum?.dsc_16bpc));
            const dsc420 = check(dscFlags, "hdmi-dsc-420", "DSC Native 4:2:0", Boolean(forum?.dsc_native_420));
            const dscAllBpp = check(dscFlags, "hdmi-dsc-all-bpp", "DSC All bpp", Boolean(forum?.dsc_all_bpp));

            function syncDscVisibility() {
                const on = dscEnable.checked;
                for (const ctrl of [dscFrl, dscSlices, dscChunk, dsc10, dsc12, dsc16, dsc420, dscAllBpp]) {
                    visible(ctrl, on);
                }
            }

            function triggerPreview() {
                syncDscVisibility();
                maxFrl.dispatchEvent(new Event("change", {bubbles: true}));
                ui.requestLivePreview?.();
            }

            function applyForceDsc(frlCode) {
                maxFrl.value = String(frlCode);
                dscEnable.checked = true;
                dscFrl.value = String(frlCode);
                scdc.checked = true;
                if (!dsc10.checked && !dsc12.checked && !dsc16.checked) {
                    dsc10.checked = true;
                    dsc12.checked = true;
                }
                dsc420.checked = true;
                if (Number(dscSlices.value) === 0) dscSlices.value = "4";
                if (Number(dscChunk.value) === 0) dscChunk.value = "8";
                triggerPreview();
            }

            button(presets, "Force DSC 24 Gbit/s (FRL 3)", () => applyForceDsc(3));
            button(presets, "Force DSC 18 Gbit/s (FRL 2)", () => applyForceDsc(2));
            button(presets, "Match DSC rate to Max FRL", () => {
                dscEnable.checked = true;
                dscFrl.value = maxFrl.value;
                triggerPreview();
            });
            button(presets, "HDMI 2.0 TMDS only (600 MHz)", () => {
                maxFrl.value = "0";
                maxTmds.value = "600";
                scdc.checked = true;
                dscEnable.checked = false;
                triggerPreview();
            });

            dscEnable.addEventListener("change", syncDscVisibility);
            syncDscVisibility();

            return {
                collect() {
                    const params = {
                        max_frl_rate: Number(maxFrl.value),
                        max_tmds_character_rate_mhz: Number(maxTmds.value),
                        scdc_present: scdc.checked,
                        dsc_1p2: dscEnable.checked,
                    };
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
                    const target = forumTarget || legacyTarget;
                    const steps = [];
                    if (!forum) steps.push(withCtaTarget({type: "add_hdmi_forum", params: {cru_defaults: false}}, target));
                    steps.push(withCtaTarget({type: "set_hdmi_forum_features", params}, target));
                    return steps;
                },
                summarize(parent, result) {
                    const after = scanHdmiBlocks(result, ctaGroups).forum;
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
                            `Chunk: ${after.dsc_max_chunk_kib != null ? after.dsc_max_chunk_kib + " KiB" : "unspecified"}` +
                            (flags.length ? ` · ${flags.join(", ")}` : ""));
                    } else {
                        add(parent, "p", "DSC 1.2 disabled.");
                    }
                },
            };
        },
    });
})();
