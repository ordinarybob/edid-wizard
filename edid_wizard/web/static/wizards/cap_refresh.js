/* Refresh caps use the server's complete signal inventory, including repeated modes. */
window.registerWizard({
    id: "cap_refresh",
    title: "Limit refresh rate",
    reviewTitle: "the refresh cap",
    description: "Remove higher refresh rates from timing lists and VRR.",
    autoPreview: true,
    checkEligibility() {
        return "";
    },
    build({root, doc, ui}) {
        const {add, group, numeric, read, list, button, adaptiveRefresh} = ui;
        if (doc.unresolved.length || !doc.modes.length) {
            const emptyOnly = !doc.modes.length && !doc.unresolved.length;
            add(root, "p", emptyOnly
                ? "No video modes were found in this EDID. Add a timing in Expert → Resolutions or open a complete EDID."
                : "Some timings could not be decoded, so a refresh cap cannot safely check every mode. Inspect or repair the affected block in Expert mode.",
            "wiz-warning");
            if (doc.unresolved.length) list(root, doc.unresolved);
            if (ui.jumpToExpert) {
                const row = add(root, "div", null, "wiz-chips");
                button(row, emptyOnly ? "Open Expert → Resolutions" : "Open Expert → Extensions",
                    () => ui.jumpToExpert(emptyOnly ? "resolutions" : "extensions"));
            }
            return null;
        }
        const peak = data => data.modes.reduce((high, row) => Math.max(high, row.signal.ceiling_hz), 0);
        const lowest = data => data.modes.reduce((low, row) => Math.min(low, row.signal.ceiling_hz), Infinity);
        const count = n => n + (n === 1 ? " timing entry" : " timing entries");
        const describe = data => count(data.modes.length) + " · highest " + peak(data).toFixed(3) + " Hz";
        const distinctRates = data => [...new Set(
            data.modes
                .map(row => Math.round(row.signal.ceiling_hz))
                .filter(n => Number.isFinite(n) && n > 0),
        )].sort((a, b) => a - b);

        function preferredModeLabel(data) {
            const firstDtd = data.base?.detailed_timings?.[0];
            if (firstDtd) {
                const h = firstDtd.h_active;
                const v = firstDtd.frame_v_active ?? firstDtd.v_active;
                const scan = firstDtd.interlaced ? "i" : "p";
                const rate = Number(firstDtd.refresh_rate.toFixed(3));
                return h + " × " + v + scan + " · " + rate + " Hz";
            }
            if (data.modes.length) {
                const top = data.modes[0].signal;
                const scan = top.interlaced ? "i" : "p";
                const rate = Number((top.rate ?? top.hz).toFixed(3));
                return top.width + " × " + top.height + scan + " · " + rate + " Hz";
            }
            return "";
        }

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
                const remaining = kept.get(id);
                if (!remaining) return true;
                if (remaining === 1) kept.delete(id);
                else kept.set(id, remaining - 1);
                return false;
            });
            if (kept.size) {
                throw new Error("The reviewed cap introduced an unexpected timing. "
                    + "Cancel and reopen Limit refresh rate to review the current EDID.");
            }
            return removed;
        }

        const advertised = adaptiveRefresh(doc).entries;
        const range = doc.base.display_range_limits;
        const docPeak = peak(doc);
        const docLowest = lowest(doc);
        const rangeMax = range?.max_v_rate_hz || 0;
        const rates = distinctRates(doc);

        const original = group(root, "Currently advertised");
        add(original, "p", describe(doc), "wiz-value");
        if (rates.length) add(original, "p", "Advertised rates: " + rates.join(", ") + " Hz");
        if (range) add(original, "p", "Vertical range " + range.min_v_rate_hz + "–" + range.max_v_rate_hz + " Hz");
        if (advertised.length) list(original, advertised);
        add(original, "p", "A timing may appear in several lists. The cap checks named rates, actual clocks, and "
            + "1000/1001 fractional and driver-inferred rates Linux can use.", "wiz-help");

        const chipRates = [30, 48, 50, 60, 75, 90, 100, 120, 144, 165, 180, 240, 360]
            .filter(hz => !(hz >= docPeak && hz >= rangeMax));
        const defaultCap = [...chipRates].reverse().find(hz => hz >= Math.floor(docLowest));

        const box = group(root, "Set the maximum");
        const maximum = numeric(box, "max-hz", "Maximum refresh (Hz)", {
            min: 1,
            value: defaultCap ?? undefined,
            placeholder: "Enter a whole number",
            tip: "refresh_cap",
        });
        const chips = add(box, "div", null, "wiz-chips");
        for (const hz of chipRates) {
            button(chips, hz + " Hz", () => {
                maximum.value = String(hz);
                maximum.dispatchEvent(new Event("input", {bubbles: true}));
                ui.requestLivePreview?.();
                maximum.focus();
            });
        }
        const strictBox = document.createElement("input");
        strictBox.type = "checkbox";
        strictBox.id = "wiz-strict-cap";
        const strictLabel = document.createElement("label");
        strictLabel.className = "wiz-check";
        strictLabel.append(strictBox, " Exact Hz limit (remove fractional rates slightly above the cap)");
        box.append(strictLabel);
        add(box, "p", "A cap can change which mode is preferred. At least one usable timing must remain.", "wiz-help");

        return {
            collect() {
                const params = {max_hz: read(maximum)};
                if (strictBox.checked) params.strict = true;
                return [{type: "cap_refresh", params}];
            },
            summarize(parent, result, steps) {
                const cap = steps[0].params.max_hz;
                const strict = Boolean(steps[0].params.strict);
                if (!result.modes.length || result.modes.some(m => strict ? !(m.signal.ceiling_hz <= cap) : !(m.signal.ceiling_hz < cap + 0.5))) {
                    throw new Error("The reviewed timing list does not satisfy this cap. "
                        + "Cancel and reopen Limit refresh rate to review the current EDID.");
                }
                const removed = removedModes(result);
                add(parent, "strong", cap + " Hz cap · " + count(removed.length) + " removed");
                add(parent, "p", describe(result));
                const preferred = preferredModeLabel(result);
                if (preferred) add(parent, "p", "Preferred mode after cap: " + preferred);
                const updated = adaptiveRefresh(result).entries;
                if (updated.length) list(parent, updated);
                else if (advertised.length) add(parent, "p", "Variable refresh disabled in this EDID.");
                if (removed.length) {
                    const details = add(parent, "details");
                    add(details, "summary", "See removed timings (" + count(removed.length) + ")");
                    const ul = add(details, "ul", null, "wiz-help");
                    const grouped = new Map();
                    for (const m of removed) {
                        const key = m.signal.label;
                        let bucket = grouped.get(key);
                        if (!bucket) {
                            bucket = {signal: m.signal, sources: [], inferred: false};
                            grouped.set(key, bucket);
                        }
                        bucket.sources.push("Block " + m.block + " · " + m.source);
                        if (m.signal.ceiling_hz <= cap) bucket.inferred = true;
                    }
                    for (const {signal, sources, inferred} of grouped.values()) {
                        const li = add(ul, "li");
                        const scan = signal.interlaced ? "i" : "p";
                        const rateText = Number(signal.hz.toFixed(3)) + " Hz";
                        const heading = signal.width + " × " + signal.height + scan + " @ " + rateText
                            + (sources.length > 1 ? " (" + sources.length + " entries)" : "");
                        add(li, "span", heading);
                        const detailParts = [sources.join(", ")];
                        if (inferred) detailParts.push("1000/1001 or driver-inferred rate exceeds cap");
                        add(li, "small", " — " + detailParts.join(" · "));
                    }
                }
            },
        };
    },
});
