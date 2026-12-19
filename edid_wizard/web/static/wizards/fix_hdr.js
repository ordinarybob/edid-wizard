/* HDR values are always decoded and quantized by the CTA editor. */
window.registerWizard({
    id: "fix-hdr",
    title: "Edit HDR metadata",
    reviewTitle: "HDR metadata",
    description: "Adjust transfer functions and luminance in a selected static HDR record.",
    build({root, doc, ui}) {
        const {add, button, check, ctaGroups, group, invalid, list, numeric, read, select} = ui;
        const choices = [];
        const available = ctaGroups(doc);
        for (const section of available) {
            section.rows.forEach((row, index) => {
                if (row.decoded?.static_metadata_type1 !== undefined) {
                    choices.push({...section, record_index: index, hdr: row.decoded});
                }
            });
        }
        if (!choices.length) choices.push(...available.map(section => ({...section, hdr: null})));
        if (!choices.length) {
            add(root, "p", "This document has no editable CTA collection. Add a CTA extension in Expert mode first.",
                "wiz-warning");
            return null;
        }
        const locations = choices.map((item, i) => [
            i, item.label + (item.hdr ? " · record " + (item.record_index + 1) : " · new HDR record"),
        ]);
        const destination = select(root, "hdr-target", "HDR destination", locations);
        const panel = add(root, "div", null, "wiz-stack");
        const channels = [
            ["max_luminance", "Peak luminance", "hdr_max_lum"],
            ["max_frame_avg_luminance", "Frame-average peak", "hdr_max_avg_lum"],
            ["min_luminance", "Minimum luminance", "hdr_min_lum"],
        ];
        const flags = [
            ["eotf_sdr", "Traditional SDR"], ["eotf_hdr", "Traditional HDR"],
            ["eotf_pq", "PQ (SMPTE ST 2084)"], ["eotf_hlg", "Hybrid Log-Gamma"],
            ["metadata_type1", "Static metadata type 1"],
        ];
        const describe = hdr => channels.map(([key, name]) => {
            const value = hdr[key + "_cd_m2"];
            const reading = value == null ? "Unspecified" : Number(value.toPrecision(8)) + " cd/m²";
            return name + " · " + reading + (hdr[key] == null ? "" : " (code " + hdr[key] + ")");
        });
        const originalFlag = (hdr, key) => !!hdr?.[key === "metadata_type1" ? "static_metadata_type1" : key];
        const panes = new Map();

        function build(item) {
            const {hdr} = item;
            const pane = add(panel, "div", null, "wiz-stack");
            const original = group(pane, "Current record");
            if (hdr) list(original, describe(hdr));
            else add(original, "p", "No static HDR record is present. Adding one cannot establish hardware support.",
                "wiz-warning-text");
            const create = hdr ? null : check(original, "create-hdr", "Create a static HDR record here");
            if (item.free != null) {
                add(original, "p", item.free + " free bytes in this block. Adding a missing luminance code needs "
                    + "one byte. No other records will be removed automatically.", "wiz-help");
            }

            const transfer = group(pane, "Transfer functions", "Presets change the checkboxes below. "
                + "Select only features the display supports.");
            const presets = add(transfer, "div", null, "wiz-chips");
            const options = add(transfer, "div", null, "wiz-grid");
            const toggles = flags.map(([key, title]) =>
                check(options, "hdr-" + key, title, originalFlag(hdr, key), {tip: key}));
            for (const [label, pq, hlg] of [
                ["SDR only", false, false], ["HDR10", true, false], ["HLG", false, true], ["HDR10 + HLG", true, true],
            ]) {
                button(presets, label, () => {
                    const state = [true, false, pq, hlg, pq || hlg];
                    toggles.forEach((control, index) => { control.checked = state[index]; });
                });
            }

            const box = group(pane, "Luminance", "Use measured values. The review shows actual encoded brightness.");
            const mode = select(box, "hdr-units", "Brightness entry", [
                ["physical", "Edit in cd/m² (nits)"], ["codes", "Replace raw codes"], ["clear", "Remove brightness codes"],
            ]);
            const physical = add(box, "div", null, "wiz-stack");
            add(physical, "p", "Leave a field blank to keep the original code. Changing peak luminance can also "
                + "change the brightness represented by the minimum code.", "wiz-help");
            const fields = add(physical, "div", null, "wiz-grid");
            const inputs = channels.map(([key, label, tip], index) => numeric(
                fields, "hdr-" + key, label + " (cd/m²)",
                {min: index === 2 ? 0 : 50, optional: true, decimal: true, tip, limit: "hdr_" + key + "_cd_m2",
                    placeholder: hdr?.[key + "_cd_m2"] ?? "Unchanged"},
            ));
            const examples = add(physical, "div", null, "wiz-chips");
            add(examples, "span", "Peak examples", "wiz-help");
            for (const nits of [400, 600, 700, 1000, 1400]) {
                button(examples, nits + " cd/m²", () => {
                    inputs[0].value = String(nits);
                    inputs[0].focus();
                });
            }
            const raw = add(box, "div", null, "wiz-stack");
            add(raw, "p", "Use one to three codes in order. Use zero for an unspecified value. Leave trailing codes blank to remove them.",
                "wiz-help");
            const rawFields = add(raw, "div", null, "wiz-grid");
            const codes = channels.map(([key, label], index) => numeric(rawFields, "code-" + key, label + " code",
                {min: 0, max: 255, optional: index !== 0, value: hdr?.[key]}));
            function showUnits() {
                physical.hidden = mode.value !== "physical";
                raw.hidden = mode.value !== "codes";
            }
            mode.addEventListener("change", showUnits);
            showUnits();

            function collect() {
                if (create && !create.checked) invalid(create, "Choose whether to create a new HDR record.");
                const params = {};
                flags.forEach(([key], i) => {
                    if (toggles[i].checked !== originalFlag(hdr, key)) params[key] = toggles[i].checked;
                });
                if (mode.value === "physical") {
                    inputs.forEach((input, i) => {
                        const value = read(input);
                        if (value === undefined) return;
                        if (!value) invalid(input, "Use a positive luminance or leave this field blank.");
                        const key = channels[i][0] + "_cd_m2";
                        if (value !== hdr?.[key]) params[key] = value;
                    });
                    const peak = params.max_luminance_cd_m2 ?? hdr?.max_luminance_cd_m2;
                    const average = params.max_frame_avg_luminance_cd_m2 ?? hdr?.max_frame_avg_luminance_cd_m2;
                    if (peak && average && average > peak) invalid(inputs[1], "The frame average exceeds the peak.");
                } else if (mode.value === "codes") {
                    const values = codes.map(read);
                    if (values[1] === undefined && values[2] !== undefined) {
                        invalid(codes[1], "Enter 0 for an unspecified frame average before the minimum code.");
                    }
                    params.luminance_codes = values.filter(value => value !== undefined);
                } else {
                    params.luminance_codes = [];
                }
                if (create && !toggles.some(t => t.checked)) invalid(toggles[0], "Choose supported HDR features.");
                if (!Object.keys(params).length) throw new Error("No HDR fields have changed.");
                const step = {type: "set_hdr_static", extension: item.extension, params};
                if (item.collection !== undefined) step.collection = item.collection;
                if (item.record_index !== undefined) params.record_index = item.record_index;
                return [step];
            }
            return {pane, collect};
        }

        function choose() {
            const item = choices[destination.selectedIndex];
            if (!panes.has(item)) panes.set(item, build(item));
            panel.replaceChildren(panes.get(item).pane);
        }
        destination.addEventListener("change", choose);
        choose();
        return {
            collect() {
                return panes.get(choices[destination.selectedIndex]).collect();
            },
            summarize(parent, result) {
                const item = choices[destination.selectedIndex];
                const target = ctaGroups(result).find(g => g.extension === item.extension && g.collection === item.collection);
                const hdr = target?.rows[item.record_index ?? item.rows.length]?.decoded;
                if (hdr?.static_metadata_type1 === undefined) throw new Error("Cannot verify the selected HDR record.");
                add(parent, "strong", item.label + " · encoded HDR settings");
                const features = flags.filter(([key]) => originalFlag(hdr, key)).map(([, title]) => title);
                add(parent, "p", features.join(", ") || "All static HDR features cleared.");
                list(parent, describe(hdr));
            },
        };
    },
});
