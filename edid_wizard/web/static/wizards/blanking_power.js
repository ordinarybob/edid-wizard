/* Guided probing task: tune vertical blanking (VTotal) for idle GPU power, QFT, or CVT-RB2/RB3. */
(() => {
    "use strict";

    const METHOD_OPTIONS = [
        ["manual-vtotal", "Manual vertical total (idle VRAM fix / QFT)"],
        ["cvt-rb", "Wider horizontal blanking (CVT-RB v1, 160 px)"],
        ["cvt-rb2", "Tight reduced blanking (CVT-RB2)"],
        ["cvt-rb3", "Adaptive-Sync (CVT-RB3)"],
    ];
    const FORMULA_METHODS = new Set(["cvt-rb", "cvt-rb2", "cvt-rb3"]);
    const DTD_MAX_CLOCK_KHZ = 655350;

    function cvtVSyncLines(width, height) {
        const ratios = [
            [4, 3, 4],
            [16, 9, 5],
            [16, 10, 6],
            [5, 4, 7],
            [15, 9, 7],
        ];
        for (const [num, den, lines] of ratios) {
            if (width === Math.floor((height * num) / (8 * den)) * 8) return lines;
        }
        return 10;
    }

    function estimateRb2VTotal(height, hz) {
        const frameUs = 1e6 / hz;
        if (!Number.isFinite(frameUs) || frameUs <= 460) return height + 15;
        const linePeriod = (frameUs - 460) / height;
        const vblank = Math.max(15, Math.floor(460 / linePeriod) + 1);
        return height + vblank;
    }

    function baseGeometry(pref, width, height, hz) {
        const dtd = pref.dtd;
        if (
            dtd &&
            !dtd.interlaced &&
            pref.width === width &&
            pref.height === height &&
            dtd.h_front_porch >= 1 &&
            dtd.h_sync_width >= 1 &&
            dtd.h_front_porch + dtd.h_sync_width <= dtd.h_blanking &&
            dtd.frame_v_front_porch >= 1 &&
            dtd.frame_v_sync_width >= 1 &&
            typeof dtd.h_sync_positive === "boolean" &&
            typeof dtd.v_sync_positive === "boolean"
        ) {
            return {
                h_blanking: dtd.h_blanking,
                h_front_porch: dtd.h_front_porch,
                h_sync_width: dtd.h_sync_width,
                h_sync_positive: dtd.h_sync_positive,
                v_front_porch: dtd.frame_v_front_porch,
                v_sync_width: dtd.frame_v_sync_width,
                v_sync_positive: dtd.v_sync_positive,
                baseVTotal: dtd.frame_v_total,
            };
        }
        return {
            h_blanking: 80,
            h_front_porch: 8,
            h_sync_width: 32,
            h_sync_positive: true,
            v_front_porch: 3,
            v_sync_width: 8,
            v_sync_positive: false,
            baseVTotal: estimateRb2VTotal(height, hz),
        };
    }

    function idleVramVTotal(baseVTotal, height, hz) {
        const frameUs = 1e6 / hz;
        const ratio = Number.isFinite(frameUs) && frameUs > 0 ? 600 / frameUs : 0;
        const minFor600Us = ratio < 0.8 ? Math.ceil(height / (1 - ratio)) : baseVTotal;
        return Math.max(Math.ceil(baseVTotal * 1.08), minFor600Us, height + 15);
    }

    function qftVTotal(baseVTotal, height) {
        return Math.max(Math.ceil(baseVTotal * 1.15), height + 15);
    }

    function solvePixelClockKhz(hz, hTotal, targetVTotal) {
        const rawKhz = (hz * hTotal * targetVTotal) / 1000;
        let clock = Math.ceil(rawKhz / 10) * 10;
        if (clock > 10 && Math.floor(((clock - 10) * 1000) / (hTotal * hz)) >= targetVTotal) {
            clock -= 10;
        }
        while (Math.floor((clock * 1000) / (hTotal * hz)) < targetVTotal) {
            clock += 10;
        }
        return clock;
    }

    function estimateTimingReadout(method, width, height, hz, vTotalOverride, pref) {
        if (!(width > 0 && height > 0 && hz > 0)) return null;
        if (method === "cvt-rb") {
            const cellWidth = Math.floor(width / 8) * 8;
            if (cellWidth < 8) return null;
            const frameUs = 1e6 / hz;
            if (!Number.isFinite(frameUs) || frameUs <= 460) return null;
            const linePeriod = (frameUs - 460) / height;
            const vsync = cvtVSyncLines(cellWidth, height);
            const vBlank = Math.max(Math.floor(460 / linePeriod) + 1, 3 + vsync + 7);
            const vTotal = height + vBlank;
            const hBlank = 160;
            const hTotal = cellWidth + hBlank;
            const clockKhz = Math.floor(((hz * hTotal * vTotal) / 1000) / 250) * 250;
            if (!(clockKhz > 0)) return null;
            const actualHz = (clockKhz * 1000) / (hTotal * vTotal);
            const vblankUs = (vBlank / vTotal) * (1e6 / actualHz);
            return {hBlank, vTotal, vBlank, vblankUs, clockKhz, actualHz};
        }
        if (method === "cvt-rb2" || method === "cvt-rb3") {
            const effWidth = method === "cvt-rb3" ? Math.floor(width / 8) * 8 : width;
            if (method === "cvt-rb3" && effWidth < 8) return null;
            const effHz = method === "cvt-rb3" ? hz * 1.00035 : hz;
            const frameUs = 1e6 / effHz;
            if (!Number.isFinite(frameUs) || frameUs <= 460) return null;
            const linePeriod = (frameUs - 460) / height;
            const vBlank = method === "cvt-rb3"
                ? Math.max(15, Math.ceil(460 / linePeriod))
                : Math.max(15, Math.floor(460 / linePeriod) + 1);
            const vTotal = height + vBlank;
            const hBlank = 80;
            const hTotal = effWidth + hBlank;
            const clockKhz = method === "cvt-rb3"
                ? Math.ceil((effHz * hTotal * vTotal) / 1000)
                : Math.floor((effHz * hTotal * vTotal) / 1000);
            if (!(clockKhz > 0)) return null;
            const actualHz = (clockKhz * 1000) / (hTotal * vTotal);
            const vblankUs = (vBlank / vTotal) * (1e6 / actualHz);
            return {hBlank, vTotal, vBlank, vblankUs, clockKhz, actualHz};
        }
        if (!(vTotalOverride > height)) return null;
        const geom = baseGeometry(pref, width, height, hz);
        const hBlank = geom.h_blanking;
        const hTotal = width + hBlank;
        const clockKhz = solvePixelClockKhz(hz, hTotal, vTotalOverride);
        const solvedVTotal = Math.floor((clockKhz * 1000) / (hTotal * hz));
        const vBlank = solvedVTotal - height;
        const actualHz = (clockKhz * 1000) / (hTotal * solvedVTotal);
        const vblankUs = (vBlank / solvedVTotal) * (1e6 / actualHz);
        return {hBlank, vTotal: solvedVTotal, vBlank, vblankUs, clockKhz, actualHz};
    }

    function modeFingerprint(mode) {
        const s = mode?.signal;
        if (!s) return "";
        return [
            mode.block,
            mode.source,
            s.width,
            s.height,
            s.interlaced ? 1 : 0,
            s.pixel_clock_khz,
            s.h_total,
            s.v_total,
        ].join("|");
    }

    function findAddedTiming(beforeDoc, afterDoc, timing) {
        const beforeCounts = new Map();
        for (const m of beforeDoc?.modes || []) {
            const fp = modeFingerprint(m);
            if (fp) beforeCounts.set(fp, (beforeCounts.get(fp) || 0) + 1);
        }
        const added = [];
        for (const m of afterDoc?.modes || []) {
            const fp = modeFingerprint(m);
            const count = beforeCounts.get(fp) || 0;
            if (count > 0) {
                beforeCounts.set(fp, count - 1);
            } else if (
                m?.signal
                && m.signal.pixel_clock_khz > 0
                && m.signal.h_total > m.signal.width
                && m.signal.v_total > m.signal.height
            ) {
                added.push(m);
            }
        }
        if (added.length === 1) return added[0];
        const pool = added.length ? added : (afterDoc?.modes || []);
        const cellWidth = Math.floor(timing.width / 8) * 8;
        const matching = pool.filter(m => {
            const s = m?.signal;
            if (!s || s.interlaced || !(s.pixel_clock_khz > 0) || !(s.h_total > s.width) || !(s.v_total > s.height)) {
                return false;
            }
            return s.height === timing.height && (s.width === timing.width || s.width === cellWidth);
        });
        if (!matching.length) return added[0] || null;
        return matching.reduce((best, cur) => {
            const bestHz = best.signal.hz ?? best.signal.rate ?? 0;
            const curHz = cur.signal.hz ?? cur.signal.rate ?? 0;
            return Math.abs(curHz - timing.refresh_hz) < Math.abs(bestHz - timing.refresh_hz) ? cur : best;
        });
    }

    window.registerWizard({
        id: "blanking-power",
        title: "Blanking & idle power",
        reviewTitle: "vertical blanking timing",
        description: "Adjust vertical blanking to fix pinned idle VRAM clocks, reduce OLED flicker, or tune CVT-RB/RB2/RB3 timings.",
        autoPreview: true,
        checkEligibility() {
            return "";
        },
        build({root, doc, ui, prefill}) {
            const {add, group, button, numeric, read, select, visible, invalid, preferredTiming} = ui;
            const pf = prefill && typeof prefill === "object" ? prefill : {};
            const pref = preferredTiming(doc);
            const initW = pf.width != null ? Number(pf.width) : pref.width;
            const initH = pf.height != null ? Number(pf.height) : pref.height;
            const initHz = pf.refresh_hz != null ? Number(pf.refresh_hz) : Number(pref.hz.toFixed(3));
            const initGeom = baseGeometry(pref, initW, initH, initHz);

            const currentBox = group(root, "Reference timing");
            add(currentBox, "p",
                `${pref.width} × ${pref.height} @ ${Number(pref.hz.toFixed(2))} Hz` +
                (pref.dtd && !pref.dtd.interlaced
                    ? ` · VTotal ${pref.dtd.frame_v_total} (${pref.dtd.frame_v_blanking} blank lines)`
                    : " · estimated baseline"),
                "wiz-value");

            const modeBox = group(
                root,
                "Active mode",
                "Adds a new timing automatically (uses DisplayID 2.0 when pixel clock or blanking exceeds EDID DTD limits).",
            );
            const dims = add(modeBox, "div", null, "wiz-grid");
            const width = numeric(dims, "blank-width", "Width (pixels)", {min: 1, value: initW});
            const height = numeric(dims, "blank-height", "Height (lines)", {min: 1, value: initH});
            const refreshHz = numeric(dims, "blank-hz", "Refresh (Hz)", {
                exclusiveMin: 0,
                decimal: true,
                value: initHz,
            });

            const presetBox = group(
                root,
                "Blanking presets",
                "Wider vertical blanking gives AMD/NVIDIA GPUs time to downclock VRAM at idle and supports QFT. Wider horizontal blanking (CVT-RB v1, 160 px) leaves room for HDMI audio; tight RB2/RB3 lowers link bandwidth.",
            );
            const chips = add(presetBox, "div", null, "wiz-chips");
            const method = select(presetBox, "blank-method", "Timing method", METHOD_OPTIONS, {
                value: "manual-vtotal",
            });
            const vTotalInput = numeric(
                presetBox,
                "blank-vtotal",
                "Vertical total override (lines)",
                {
                    min: initH + 1,
                    max: 65536,
                    value: idleVramVTotal(initGeom.baseVTotal, initH, initHz),
                    note: "Used with manual-vtotal. The backend solves VTotal from the computed 10 kHz-aligned pixel clock and refresh rate.",
                },
            );

            const readout = add(presetBox, "p", "", "wiz-value");
            const readoutNote = add(presetBox, "p", "", "wiz-help");
            const clockWarn = add(presetBox, "p", "", "wiz-warning-text");
            clockWarn.hidden = true;

            function currentNumbers() {
                return {
                    w: Number(width.value),
                    h: Number(height.value),
                    hz: Number(refreshHz.value),
                    vt: Number(vTotalInput.value),
                };
            }

            function updateReadout() {
                const {w, h, hz, vt} = currentNumbers();
                if (Number.isFinite(h) && h >= 1) vTotalInput.min = String(Math.floor(h) + 1);
                const est = estimateTimingReadout(method.value, w, h, hz, vt, pref);
                if (!est) {
                    readout.textContent = method.value === "manual-vtotal"
                        ? "Enter valid resolution, refresh rate, and vertical total."
                        : "Enter valid resolution and refresh rate.";
                    readoutNote.textContent = "";
                    clockWarn.hidden = true;
                    return;
                }
                readout.textContent =
                    `Estimated blanking: ${est.hBlank} px H · ${Math.round(est.vblankUs)} µs V ` +
                    `(${est.vBlank} lines · VTotal ${est.vTotal}) · ` +
                    `Estimated pixel clock: ${(est.clockKhz / 1000).toFixed(2)} MHz`;
                if (method.value === "manual-vtotal") {
                    readoutNote.textContent =
                        `Approx. refresh with 10 kHz clock alignment: ${est.actualHz.toFixed(3)} Hz.`;
                } else if (method.value === "cvt-rb") {
                    readoutNote.textContent =
                        "Formula target (cvt-rb, 160 px HBlank, 250 kHz clock alignment); exact quantized clock is verified on review.";
                } else {
                    readoutNote.textContent =
                        `Formula target (${method.value}, 80 px HBlank); exact quantized clock is verified on review.`;
                }
                if (est.clockKhz > DTD_MAX_CLOCK_KHZ) {
                    clockWarn.textContent =
                        "Estimated pixel clock exceeds the 655.35 MHz EDID DTD limit — automatic placement will use DisplayID 2.0.";
                    clockWarn.hidden = false;
                } else {
                    clockWarn.hidden = true;
                }
            }

            function syncMethodUi() {
                visible(vTotalInput, method.value === "manual-vtotal");
                updateReadout();
            }

            function notifyAndPreview(source) {
                syncMethodUi();
                source.dispatchEvent(new Event("input", {bubbles: true}));
                ui.requestLivePreview?.();
            }

            function applyPreset(name) {
                const w = Number(width.value) || initW;
                const h = Number(height.value) || initH;
                const hz = Number(refreshHz.value) || initHz;
                if (FORMULA_METHODS.has(name)) {
                    method.value = name;
                    notifyAndPreview(method);
                    return;
                }
                const geom = baseGeometry(pref, w, h, hz);
                const targetVt = name === "qft"
                    ? qftVTotal(geom.baseVTotal, h)
                    : idleVramVTotal(geom.baseVTotal, h, hz);
                method.value = "manual-vtotal";
                vTotalInput.value = String(targetVt);
                notifyAndPreview(vTotalInput);
            }

            button(chips, "Wider horizontal blanking (CVT-RB v1)", () => applyPreset("cvt-rb"));
            button(chips, "Tight reduced blanking (CVT-RB2)", () => applyPreset("cvt-rb2"));
            button(chips, "Adaptive-Sync (CVT-RB3)", () => applyPreset("cvt-rb3"));
            button(chips, "Idle VRAM clock fix (wider vblank)", () => applyPreset("idle-vram"));
            button(chips, "Low-latency QFT (+15% vtotal)", () => applyPreset("qft"));

            // Apply optional prefill preset or explicit v_total.
            const rawPreset = typeof pf.preset === "string"
                ? pf.preset
                : (typeof pf.method === "string" ? pf.method : "");
            if (pf.v_total != null) {
                method.value = "manual-vtotal";
                vTotalInput.value = String(Number(pf.v_total));
            } else if (rawPreset) {
                const key = rawPreset.trim().toLowerCase();
                if (key === "cvt-rb" || key === "rb1" || key === "cvt-rb1") {
                    method.value = "cvt-rb";
                } else if (key === "cvt-rb2" || key === "rb2") {
                    method.value = "cvt-rb2";
                } else if (key === "cvt-rb3" || key === "rb3") {
                    method.value = "cvt-rb3";
                } else if (key === "qft" || key === "low-latency-qft") {
                    method.value = "manual-vtotal";
                    vTotalInput.value = String(qftVTotal(initGeom.baseVTotal, initH));
                } else if (key === "idle" || key === "idle-vram" || key === "idle-power") {
                    method.value = "manual-vtotal";
                    vTotalInput.value = String(idleVramVTotal(initGeom.baseVTotal, initH, initHz));
                } else if (key === "manual-vtotal" || key === "manual") {
                    method.value = "manual-vtotal";
                }
            }

            method.addEventListener("change", syncMethodUi);
            width.addEventListener("input", updateReadout);
            height.addEventListener("input", updateReadout);
            refreshHz.addEventListener("input", updateReadout);
            vTotalInput.addEventListener("input", () => {
                if (method.value !== "manual-vtotal") method.value = "manual-vtotal";
                updateReadout();
            });
            syncMethodUi();

            return {
                collect() {
                    const w = read(width);
                    const h = read(height);
                    const hz = read(refreshHz);
                    if (!(hz > 0)) invalid(refreshHz, "Enter a positive refresh rate.");
                    const chosen = method.value;
                    if (FORMULA_METHODS.has(chosen)) {
                        return [{
                            type: "program_timing",
                            params: {
                                target: "auto",
                                method: chosen,
                                width: w,
                                height: h,
                                refresh_hz: hz,
                                interlaced: false,
                            },
                        }];
                    }
                    const geom = baseGeometry(pref, w, h, hz);
                    const minVt = h + Math.max(1, geom.v_front_porch + geom.v_sync_width);
                    const vt = read(vTotalInput);
                    if (vt < minVt) {
                        invalid(vTotalInput, `Vertical total must be at least ${minVt} lines for ${h} active lines.`);
                    }
                    const hTotal = w + geom.h_blanking;
                    const clockKhz = solvePixelClockKhz(hz, hTotal, vt);
                    return [{
                        type: "program_timing",
                        params: {
                            target: "auto",
                            method: "manual-vtotal",
                            width: w,
                            height: h,
                            refresh_hz: hz,
                            interlaced: false,
                            manual: {
                                h_front_porch: geom.h_front_porch,
                                h_sync_width: geom.h_sync_width,
                                h_blanking: geom.h_blanking,
                                h_sync_positive: geom.h_sync_positive,
                                v_front_porch: geom.v_front_porch,
                                v_sync_width: geom.v_sync_width,
                                v_sync_positive: geom.v_sync_positive,
                                pixel_clock_khz: clockKhz,
                                adjust_pixel_clock: false,
                            },
                        },
                    }];
                },
                summarize(parent, result, steps) {
                    const timing = steps[0].params;
                    add(parent, "strong",
                        `Add ${timing.width} × ${timing.height} @ ${Number(timing.refresh_hz.toFixed(3))} Hz (${timing.method})`);
                    const addedMode = findAddedTiming(doc, result, timing);
                    if (addedMode?.signal) {
                        const s = addedMode.signal;
                        const clockKhz = Number(s.pixel_clock_khz);
                        const hTotal = Number(s.h_total);
                        const vTotal = Number(s.v_total);
                        const hBlank = hTotal - Number(s.width);
                        const vBlank = vTotal - Number(s.height);
                        const actualHz = Number.isFinite(Number(s.hz)) && Number(s.hz) > 0
                            ? Number(s.hz)
                            : (clockKhz * 1000) / (hTotal * vTotal);
                        const vblankUs = (vBlank / vTotal) * (1e6 / actualHz);
                        add(parent, "p",
                            `Pixel clock: ${(clockKhz / 1000).toFixed(3)} MHz (${actualHz.toFixed(3)} Hz) · ` +
                            `HBlank: ${hBlank} px (HTotal ${hTotal}) · ` +
                            `VTotal: ${vTotal} lines (${vBlank} blank · ~${Math.round(vblankUs)} µs)`,
                            "wiz-help");
                    } else if (timing.method === "manual-vtotal" && timing.manual) {
                        const m = timing.manual;
                        const hTotal = timing.width + m.h_blanking;
                        const solvedVt = Math.floor((m.pixel_clock_khz * 1000) / (hTotal * timing.refresh_hz));
                        const vBlank = solvedVt - timing.height;
                        const actualHz = (m.pixel_clock_khz * 1000) / (hTotal * solvedVt);
                        const vblankUs = (vBlank / solvedVt) * (1e6 / actualHz);
                        add(parent, "p",
                            `Pixel clock: ${(m.pixel_clock_khz / 1000).toFixed(3)} MHz (${actualHz.toFixed(3)} Hz) · ` +
                            `HBlank: ${m.h_blanking} px (HTotal ${hTotal}) · ` +
                            `VTotal: ${solvedVt} lines (${vBlank} blank · ~${Math.round(vblankUs)} µs)`,
                            "wiz-help");
                    }
                    const beforeExts = Array.isArray(doc.extensions) ? doc.extensions.length : 0;
                    const afterExts = Array.isArray(result.extensions) ? result.extensions.length : 0;
                    if (afterExts > beforeExts) {
                        add(parent, "p",
                            "Added a new DisplayID 2.0 extension automatically to hold this timing.",
                            "wiz-help");
                    }
                },
            };
        },
    });
})();
