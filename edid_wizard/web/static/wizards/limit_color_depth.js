/* The setting limits advertised input formats, independently of panel color depth. */
window.registerWizard({
    id: "limit-color-depth",
    title: "Limit color depth",
    reviewTitle: "the input depth limit",
    description: "Restrict high bit-depth input formats across HDMI, DisplayID and the base EDID.",
    build({root, doc, ui}) {
        const {group, add, ctaGroups, select, check, list, invalid} = ui;
        const input = doc.base.features?.video_input;
        if (!input?.is_digital) {
            add(root, "p", "Input depth limits require a digital display.", "wiz-warning");
            return null;
        }
        const records = data => ctaGroups(data).flatMap(g => g.rows.map(r => r.decoded).filter(Boolean));
        const base422 = data => data.base.edid_revision === 4 && data.base.features.color_type.includes("4:2:2");
        const cta422 = ext => ext.tag === 2 && ext.decoded?.ycbcr422;
        const isDolbyVision = block => block.profile !== undefined && block.version !== undefined;
        function describe(data) {
            const report = [];
            const depth = data.base.features.video_input.bit_depth;
            if (depth) report.push("Base digital input · " + depth + " bpc");
            if (base422(data)) report.push("Base YCbCr 4:2:2 · no separate depth limit");
            for (const block of records(data)) {
                if (block.interface_bit_depth) {
                    report.push("VESA display device input · " + block.interface_bit_depth + " bpc");
                }
                for (const [key, name, suffix] of [
                    ["dc_", "HDMI Deep Color", "bit"], ["dc_420_", "HDMI 4:2:0", "bit"],
                    ["dsc_", "Display Stream Compression", "bpc"],
                ]) {
                    const values = [10, 12, 16].filter(n => block[key + (suffix === "bit" ? n * 3 : n) + suffix]);
                    if (values.length) report.push(name + " · " + values.join(", ") + " bpc");
                }
                if (isDolbyVision(block)) report.push("Dolby Vision");
            }
            for (const ext of data.extensions) {
                const block = ext.decoded;
                if (!block) continue;
                if (cta422(ext)) {
                    report.push("CTA block " + ext.index + " YCbCr 4:2:2 · up to 12 bpc");
                }
                if (ext.tag === 0x40) {
                    const label = "DI-EXT " + ext.index;
                    report.push(label + " · " + block.data_format + " (preserved)");
                    for (const [name, values] of [
                        ["B/G/R", block.bgr_depths], ["Cb/Y/Cr or Pb/Y/Pr", block.component_depths],
                    ]) {
                        if (values.some(n => n !== null)) {
                            const bits = values.map(n => n ?? "unspecified").join("/");
                            report.push(label + " " + name + " · " + bits + " bpc");
                        }
                    }
                }
                const p = block.display_params;
                if (p?.color_depth) report.push("DisplayID input · " + p.color_depth + " bpc");
                const f = block.interface_features;
                if (!f) continue;
                for (const [name, values] of [
                    ["RGB", f.rgb], ["YCbCr 4:4:4", f.ycbcr444], ["YCbCr 4:2:2", f.ycbcr422], ["YCbCr 4:2:0", f.ycbcr420],
                ]) {
                    if (values.length) report.push("DisplayID " + name + " · " + values.join(", ") + " bpc");
                }
            }
            return report;
        }
        const detected = describe(doc);
        const current = group(root, "Advertised inputs");
        list(current, detected.length ? detected : ["No explicit higher input depths were found."]);
        const box = group(root, "Choose an input limit", "This limits what the EDID advertises. The panel’s native "
            + "depth and the graphics driver’s actual output are separate.");
        const options = [8, 10, 12, 14, 16];
        if (!doc.six_bpc_restriction) options.unshift(6);
        const depth = select(box, "max-bpc", "Maximum bits per component", [
            ["", "Choose a limit"], ...options.map(n => [n, n + " bpc"]),
        ], {tip: "input_depth_limit"});
        const note = base422(doc) || doc.extensions.some(cta422)
            ? add(box, "p", "Below 12 bpc, the base and CTA 4:2:2 flags are removed because they allow "
                + "12-bit samples independently of Deep Color. DisplayID lists 4:2:2 depths separately.", "wiz-help")
            : null;
        const profiles = records(doc).filter(isDolbyVision);
        const requiresRemoval = profiles.some(block => !block.profile || block.issues?.length);
        const dolby = profiles.length
            ? check(box, "remove-dolby", "Remove Dolby Vision from this EDID", false,
                {note: requiresRemoval ? "Required at every depth because this Dolby Vision layout cannot be verified."
                    : "Required below 12 bpc. Other HDR metadata stays intact."})
            : null;
        depth.addEventListener("change", () => {
            const allows12 = Number(depth.value) >= 12;
            if (note) note.hidden = allows12;
            if (dolby && allows12 && !requiresRemoval) dolby.checked = false;
        });
        return {
            collect() {
                if (!options.some(n => String(n) === depth.value)) invalid(depth, "Choose a color depth limit.");
                return [{type: "limit_color_depth", params: {
                    max_bpc: Number(depth.value), remove_dolby_vision: dolby?.checked || false,
                }}];
            },
            summarize(parent, result, steps) {
                const {max_bpc, remove_dolby_vision} = steps[0].params;
                add(parent, "strong", "Advertised input limit · " + max_bpc + " bpc");
                if (remove_dolby_vision) add(parent, "p", "Dolby Vision removed.", "wiz-warning-text");
                const report = describe(result);
                if (report.length) list(parent, report);
                else add(parent, "p", "No explicit higher input depths remain.");
            },
        };
    },
});
