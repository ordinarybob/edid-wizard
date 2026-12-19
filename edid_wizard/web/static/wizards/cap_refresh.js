/* Refresh caps use the server's complete signal inventory, including repeated modes. */
window.registerWizard({
    id: "cap_refresh",
    title: "Cap refresh rate",
    reviewTitle: "the refresh cap",
    description: "Remove higher refresh rates from every timing list and narrow variable refresh.",
    build({root, doc, ui}) {
        const {add, group, numeric, read, list, button, adaptiveRefresh} = ui;
        if (doc.unresolved.length || !doc.modes.length) {
            add(root, "p", "A complete list of video modes is required. Reload the original EDID.", "wiz-warning");
            list(root, doc.unresolved);
            return null;
        }
        const peak = data => data.modes.reduce((high, row) => Math.max(high, row.signal.ceiling_hz), 0);
        const count = n => n + (n === 1 ? " timing entry" : " timing entries");
        const describe = data => count(data.modes.length) + " · highest " + peak(data).toFixed(3) + " Hz";
        // A surviving timing can change slot or move from CTA to the base block.
        // Match the complete signal, including sync polarity, once per occurrence.
        function removedModes(result) {
            const key = signal => JSON.stringify(signal, Object.keys(signal).sort());
            const kept = new Map();
            for (const {signal} of result.modes) {
                const id = key(signal);
                kept.set(id, (kept.get(id) || 0) + 1);
            }
            const removed = doc.modes.filter(({signal}) => {
                const id = key(signal);
                const count = kept.get(id);
                if (!count) return true;
                if (count === 1) kept.delete(id);
                else kept.set(id, count - 1);
                return false;
            });
            if (kept.size) throw new Error("The reviewed cap introduced an unexpected timing.");
            return removed;
        }
        const advertised = adaptiveRefresh(doc).entries;
        const range = doc.base.display_range_limits;
        const original = group(root, "Currently advertised");
        add(original, "p", describe(doc), "wiz-value");
        if (range) add(original, "p", "Vertical range " + range.min_v_rate_hz + "–" + range.max_v_rate_hz + " Hz");
        if (advertised.length) list(original, advertised);
        add(original, "p", "A timing may appear in several lists. The cap checks named rates, actual clocks and "
            + "alternate rates Linux can use.", "wiz-help");
        const box = group(root, "Set the maximum");
        const maximum = numeric(box, "max-hz", "Maximum refresh (Hz)", {
            min: 1, placeholder: "Enter a whole number", tip: "refresh_cap",
        });
        const chips = add(box, "div", null, "wiz-chips");
        for (const hz of [60, 100, 120, 144, 165, 240]) {
            if (hz > Math.max(peak(doc), range?.max_v_rate_hz || 0)) continue;
            button(chips, hz + " Hz", () => {
                maximum.value = String(hz);
                maximum.focus();
            });
        }
        add(box, "p", "A cap can change which mode is preferred. At least one usable timing must remain.", "wiz-help");
        return {
            collect() {
                return [{type: "cap_refresh", params: {max_hz: read(maximum)}}];
            },
            summarize(parent, result, steps) {
                const cap = steps[0].params.max_hz;
                if (!result.modes.length || result.modes.some(m => !(m.signal.ceiling_hz <= cap))) {
                    throw new Error("The reviewed timing list does not satisfy this cap.");
                }
                const removed = removedModes(result);
                add(parent, "strong", cap + " Hz cap · " + count(removed.length) + " removed");
                add(parent, "p", describe(result));
                const updated = adaptiveRefresh(result).entries;
                if (updated.length) list(parent, updated);
                else if (advertised.length) add(parent, "p", "Variable refresh disabled in this EDID.");
                if (removed.length) {
                    const details = add(parent, "details");
                    add(details, "summary", "See removed timings");
                    list(details, removed.map(m => "Block " + m.block + " · " + m.source + " · " + m.signal.label
                        + (m.signal.ceiling_hz <= cap ? " · Linux can run this timing above the cap" : "")));
                }
            },
        };
    },
});
