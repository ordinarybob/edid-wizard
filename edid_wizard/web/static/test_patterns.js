/* CSP-strict visual sanity check patterns (chroma subsampling, 8-bit gradient/banding, motion/flicker). */
(() => {
    "use strict";

    const api = window.EDIDWIZ = window.EDIDWIZ || {};
    const instances = new WeakMap();
    let mountSeq = 0;

    const CANVAS_WIDTH = 760;
    const CHROMA_HEIGHT = 236;
    const GRADIENT_HEIGHT = 220;
    const MOTION_HEIGHT = 160;
    const HUD_INTERVAL_MS = 250;
    const MAX_DELTAS = 120;
    const MIN_SAMPLES_FOR_DROP = 8;
    const MAX_FRAME_GAP_MS = 250;

    const TABS = Object.freeze([
        Object.freeze({
            id: "chroma",
            label: "Chroma 4:4:4 vs 4:2:0",
            caption: "Rendered 1:1 to device pixels. If colored 1-pixel bars or text look smeared or fringed, the link is subsampling to 4:2:2/4:2:0.",
        }),
        Object.freeze({
            id: "gradient",
            label: "Gradient & banding (8-bit canvas)",
            caption: "Browser 2D canvases render 8-bit sRGB, so fine steps in dark ramps are normal without dithering. Use this to spot severe quantization, crushing, or GPU LUT errors, and rely on hardware debugfs signal telemetry above to verify 10/12-bit wire depth.",
        }),
        Object.freeze({
            id: "motion",
            label: "Motion & flicker bar",
            caption: "Shows jitter, frame skipping, or brightness flicker during the trial. Tab switches and window pauses are excluded from dropped-frame counts.",
        }),
    ]);

    const GRADIENT_STRIPS = Object.freeze([
        Object.freeze({label: "Dark gray ramp (0 \u2192 25%)", from: [0, 0, 0], to: [0x40, 0x40, 0x40], fromHex: "#000000", toHex: "#404040"}),
        Object.freeze({label: "Neutral gray ramp (0 \u2192 100%)", from: [0, 0, 0], to: [0xff, 0xff, 0xff], fromHex: "#000000", toHex: "#ffffff"}),
        Object.freeze({label: "Deep blue ramp (0 \u2192 40%)", from: [0, 0, 0], to: [0x08, 0x20, 0x68], fromHex: "#000000", toHex: "#082068"}),
        Object.freeze({label: "Rich blue ramp (0 \u2192 100%)", from: [0, 0, 0], to: [0x2a, 0x6c, 0xff], fromHex: "#000000", toHex: "#2a6cff"}),
    ]);

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text != null) node.textContent = String(text);
        return node;
    }

    function getCtx(canvas) {
        if (!canvas || typeof canvas.getContext !== "function") return null;
        try {
            return canvas.getContext("2d");
        } catch (_) {
            return null;
        }
    }

    function getDpr() {
        const raw = Number(window.devicePixelRatio);
        return Number.isFinite(raw) && raw > 0 ? raw : 1;
    }

    function prefersReducedMotion() {
        try {
            return Boolean(
                typeof window.matchMedia === "function" &&
                window.matchMedia("(prefers-reduced-motion: reduce)")?.matches
            );
        } catch (_) {
            return false;
        }
    }

    function measureCanvasCssWidth(view, panel, canvas) {
        let raw = 0;
        if (view && !view.hidden) {
            raw = view.clientWidth ||
                (typeof view.getBoundingClientRect === "function" ? view.getBoundingClientRect().width : 0);
        }
        if (!raw && panel) {
            let padX = 0;
            if (typeof window.getComputedStyle === "function") {
                try {
                    const ps = window.getComputedStyle(panel);
                    padX = (parseFloat(ps.paddingLeft) || 0) + (parseFloat(ps.paddingRight) || 0);
                } catch (_) { /* Ignore style lookup failures. */ }
            }
            const pWidth = panel.clientWidth ||
                (typeof panel.getBoundingClientRect === "function" ? panel.getBoundingClientRect().width : 0);
            if (pWidth > padX) raw = pWidth - padX;
        }
        if (!raw || !Number.isFinite(raw)) return CANVAS_WIDTH;
        let borderX = 2;
        if (canvas && typeof window.getComputedStyle === "function") {
            try {
                const cs = window.getComputedStyle(canvas);
                borderX = (parseFloat(cs.borderLeftWidth) || 0) + (parseFloat(cs.borderRightWidth) || 0);
            } catch (_) { /* Keep default 2px border estimate. */ }
        }
        return Math.max(1, raw - borderX);
    }

    function fillStripeRect(data, stride, maxH, x0, y0, w, h, colorA, colorB, horizontal) {
        const xEnd = Math.min(stride, x0 + w);
        const yEnd = Math.min(maxH, y0 + h);
        for (let y = Math.max(0, y0); y < yEnd; y++) {
            const dy = y - y0;
            const rowOff = y * stride;
            for (let x = Math.max(0, x0); x < xEnd; x++) {
                const dx = x - x0;
                const c = (horizontal ? (dy & 1) : (dx & 1)) ? colorB : colorA;
                const off = (rowOff + x) * 4;
                data[off] = c[0];
                data[off + 1] = c[1];
                data[off + 2] = c[2];
                data[off + 3] = 255;
            }
        }
    }

    function fillCheckerRect(data, stride, maxH, x0, y0, w, h, colorA, colorB) {
        const xEnd = Math.min(stride, x0 + w);
        const yEnd = Math.min(maxH, y0 + h);
        for (let y = Math.max(0, y0); y < yEnd; y++) {
            const dy = y - y0;
            const rowOff = y * stride;
            for (let x = Math.max(0, x0); x < xEnd; x++) {
                const dx = x - x0;
                const c = ((dx + dy) & 1) ? colorB : colorA;
                const off = (rowOff + x) * 4;
                data[off] = c[0];
                data[off + 1] = c[1];
                data[off + 2] = c[2];
                data[off + 3] = 255;
            }
        }
    }

    function drawChromaPattern(canvas, dpr) {
        const ctx = getCtx(canvas);
        if (!ctx) return;
        const w = canvas.width || CANVAS_WIDTH;
        const h = canvas.height || CHROMA_HEIGHT;
        const scale = Math.max(1, Math.min(4, dpr || 1));

        ctx.imageSmoothingEnabled = false;
        ctx.fillStyle = "#000000";
        ctx.fillRect(0, 0, w, h);

        const red = [255, 0, 0];
        const blue = [0, 0, 255];
        const magenta = [255, 0, 255];
        const cyan = [0, 255, 255];
        const green = [0, 255, 0];
        const yellow = [255, 255, 0];

        const pairs = [
            [red, cyan],
            [blue, yellow],
            [magenta, green],
            [red, blue],
        ];
        const pad = Math.max(4, Math.round(8 * scale));
        const bandH = Math.max(16, Math.round(44 * scale));
        const gap = Math.max(4, Math.round(8 * scale));
        const usableW = Math.max(16, w - pad * 2 - gap * 3);
        const cellW = Math.max(4, Math.floor(usableW / 4));
        const vY = pad;
        const hY = vY + bandH + gap;
        const ckY = hY + bandH + gap;
        const ckH = Math.max(12, Math.round(24 * scale));
        const patternH = Math.min(h, ckY + ckH);

        if (typeof ctx.createImageData === "function" && typeof ctx.putImageData === "function") {
            // Allocate ImageData only for the 1-device-pixel stripe/checker region (not the legend below).
            const img = ctx.createImageData(w, patternH);
            const buf = img.data;
            for (let i = 3; i < buf.length; i += 4) buf[i] = 255;

            for (let i = 0; i < pairs.length; i++) {
                const x0 = pad + i * (cellW + gap);
                fillStripeRect(buf, w, patternH, x0, vY, cellW, bandH, pairs[i][0], pairs[i][1], false);
                fillStripeRect(buf, w, patternH, x0, hY, cellW, bandH, pairs[i][0], pairs[i][1], true);
            }

            const ckHalf = Math.max(4, Math.floor((w - pad * 2 - gap) / 2));
            fillCheckerRect(buf, w, patternH, pad, ckY, ckHalf, ckH, red, cyan);
            fillCheckerRect(buf, w, patternH, pad + ckHalf + gap, ckY, ckHalf, ckH, magenta, green);
            ctx.putImageData(img, 0, 0);
        } else {
            // Minimal fallback if a stubbed context lacks ImageData.
            for (let i = 0; i < pairs.length; i++) {
                const x0 = pad + i * (cellW + gap);
                const cA = `rgb(${pairs[i][0].join(",")})`;
                const cB = `rgb(${pairs[i][1].join(",")})`;
                for (let x = 0; x < cellW; x++) {
                    ctx.fillStyle = (x & 1) ? cB : cA;
                    ctx.fillRect(x0 + x, vY, 1, bandH);
                }
                for (let y = 0; y < bandH; y++) {
                    ctx.fillStyle = (y & 1) ? cB : cA;
                    ctx.fillRect(x0, hY + y, cellW, 1);
                }
            }
        }

        // Caption strip separating bars from the colored text legend.
        const capFontPx = Math.max(9, Math.round(10 * scale));
        ctx.font = `${capFontPx}px "Cascadia Mono", "Liberation Mono", monospace`;
        ctx.textBaseline = "top";
        ctx.fillStyle = "#ffffff";
        ctx.fillText(
            "TOP: 1px vertical bars (R/C, B/Y, M/G, R/B)  \u2022  MID: 1px horizontal bars  \u2022  LOW: 1x1 checkerboard",
            pad,
            ckY + ckH + Math.round(5 * scale),
            Math.max(16, w - pad * 2),
        );

        // Crisp RGB / YCbCr chroma text legend on dark and high-contrast colored strips.
        const legendY = ckY + ckH + Math.round(22 * scale);
        const legendH = Math.max(Math.round(56 * scale), h - legendY - pad);
        const halfW = Math.max(16, Math.floor((w - pad * 2 - gap) / 2));
        const rightBoxX = pad + halfW + gap;
        const swatchGap = Math.max(2, Math.round(4 * scale));
        const swatchH = Math.max(12, Math.floor((legendH - swatchGap) / 2));

        ctx.fillStyle = "#000000";
        ctx.fillRect(0, legendY, w, Math.max(0, h - legendY));
        ctx.fillStyle = "#10161f";
        ctx.fillRect(pad, legendY, halfW, legendH);
        ctx.fillStyle = "#0000ff";
        ctx.fillRect(rightBoxX, legendY, halfW, swatchH);
        ctx.fillStyle = "#ff0000";
        ctx.fillRect(rightBoxX, legendY + swatchH + swatchGap, halfW, swatchH);

        const legendFontPx = Math.max(10, Math.round(12 * scale));
        const textPad = Math.max(4, Math.round(8 * scale));
        const textMaxW = Math.max(16, halfW - textPad * 2);
        const lineStep = Math.round(16 * scale);
        const topInset = Math.round(6 * scale);
        ctx.font = `bold ${legendFontPx}px "Cascadia Mono", "Liberation Mono", monospace`;
        ctx.textBaseline = "top";
        const rightTextX = rightBoxX + textPad;

        ctx.fillStyle = "#ff0000";
        ctx.fillText("1px RED    RGB 4:4:4  |  YCbCr 4:4:4", pad + textPad, legendY + topInset, textMaxW);
        ctx.fillStyle = "#00ffff";
        ctx.fillText("1px CYAN   Sharp edges = full chroma", pad + textPad, legendY + topInset + lineStep, textMaxW);
        ctx.fillStyle = "#ff00ff";
        ctx.fillText("1px MAGENTA  Fringing = 4:2:2 / 4:2:0", pad + textPad, legendY + topInset + lineStep * 2, textMaxW);
        ctx.fillStyle = "#00ff00";
        ctx.fillText("V-bars & H-bars test X/Y subsampling", pad + textPad, legendY + topInset + lineStep * 3, textMaxW);

        const swatchTextOffset = Math.max(2, Math.floor((swatchH - legendFontPx) / 2));
        ctx.fillStyle = "#ff0000";
        ctx.fillText("RED ON BLUE  \u2022  4:4:4 TEST", rightTextX, legendY + swatchTextOffset, textMaxW);
        ctx.fillStyle = "#00ffff";
        ctx.fillText("CYAN ON RED  \u2022  4:4:4 TEST", rightTextX, legendY + swatchH + swatchGap + swatchTextOffset, textMaxW);
    }

    function ensureChromaRendered(state) {
        const canvas = state.chromaCanvas;
        if (!canvas || state.disposed) return;
        const dpr = getDpr();
        const cssWidth = measureCanvasCssWidth(state.chromaView, state.panel, canvas);
        const devW = Math.max(320, Math.floor(cssWidth * dpr));
        const devH = Math.max(CHROMA_HEIGHT, Math.round(CHROMA_HEIGHT * dpr));

        if (state.chromaDprNoteEl) {
            const fractional = Math.abs(dpr - Math.round(dpr)) > 0.001;
            if (fractional) {
                state.chromaDprNoteEl.textContent =
                    `Note: Display scaling is ${Math.round(dpr * 100)}% (fractional DPR). ` +
                    "Set 100% or 200% browser/compositor zoom for guaranteed 1:1 physical panel pixels.";
                state.chromaDprNoteEl.hidden = false;
            } else {
                state.chromaDprNoteEl.textContent = "";
                state.chromaDprNoteEl.hidden = true;
            }
        }

        if (state.chromaCache &&
            state.chromaCache.w === devW &&
            state.chromaCache.h === devH &&
            state.chromaCache.dpr === dpr) {
            return;
        }

        canvas.width = devW;
        canvas.height = devH;
        canvas.style.boxSizing = "content-box";
        canvas.style.width = (devW / dpr) + "px";
        canvas.style.height = (devH / dpr) + "px";
        canvas.style.imageRendering = "pixelated";

        drawChromaPattern(canvas, dpr);
        state.chromaCache = {w: devW, h: devH, dpr};
    }

    function fillGradientStrip(img, w, barH, fromRgb, toRgb, dither, seedStart) {
        const buf = img.data;
        const denom = w > 1 ? w - 1 : 1;
        const r0 = fromRgb[0];
        const g0 = fromRgb[1];
        const b0 = fromRgb[2];
        const dr = toRgb[0] - r0;
        const dg = toRgb[1] - g0;
        const db = toRgb[2] - b0;

        if (!dither) {
            const rowBytes = w * 4;
            for (let x = 0; x < w; x++) {
                const t = x / denom;
                const off = x * 4;
                buf[off] = Math.round(r0 + dr * t);
                buf[off + 1] = Math.round(g0 + dg * t);
                buf[off + 2] = Math.round(b0 + db * t);
                buf[off + 3] = 255;
            }
            for (let y = 1; y < barH; y++) {
                buf.copyWithin(y * rowBytes, 0, rowBytes);
            }
            return;
        }

        // Synthesize triangular-PDF ±1 LSB dithered gradient directly offscreen (zero getImageData GPU readbacks).
        let seed = seedStart >>> 0;
        for (let y = 0; y < barH; y++) {
            const rowOff = y * w * 4;
            for (let x = 0; x < w; x++) {
                const t = x / denom;
                seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
                const u1 = seed / 4294967296;
                seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
                const u2 = seed / 4294967296;
                const noise = (u1 + u2 - 1) * 1.2;
                const off = rowOff + x * 4;
                const r = Math.round(r0 + dr * t + noise);
                const g = Math.round(g0 + dg * t + noise);
                const b = Math.round(b0 + db * t + noise);
                buf[off] = r < 0 ? 0 : (r > 255 ? 255 : r);
                buf[off + 1] = g < 0 ? 0 : (g > 255 ? 255 : g);
                buf[off + 2] = b < 0 ? 0 : (b > 255 ? 255 : b);
                buf[off + 3] = 255;
            }
        }
    }

    function drawGradientPattern(canvas, dither) {
        const ctx = getCtx(canvas);
        if (!ctx) return;
        const w = canvas.width || CANVAS_WIDTH;
        const h = canvas.height || GRADIENT_HEIGHT;
        ctx.fillStyle = "#000000";
        ctx.fillRect(0, 0, w, h);

        const topPad = 6;
        const labelH = 15;
        const barH = 33;
        const rowGap = 5;
        const canImageData = typeof ctx.createImageData === "function" && typeof ctx.putImageData === "function";
        const stripImg = canImageData ? ctx.createImageData(w, barH) : null;

        ctx.font = '11px "Cascadia Mono", "Liberation Mono", monospace';
        ctx.textBaseline = "top";

        for (let i = 0; i < GRADIENT_STRIPS.length; i++) {
            const strip = GRADIENT_STRIPS[i];
            const yLabel = topPad + i * (labelH + barH + rowGap);
            const yBar = yLabel + labelH;
            ctx.fillStyle = "#bdcddd";
            ctx.fillText(strip.label + (dither ? " [dither on]" : ""), 8, yLabel);

            if (stripImg) {
                fillGradientStrip(stripImg, w, barH, strip.from, strip.to, dither, 0x9e3779b9 + i * 7919);
                ctx.putImageData(stripImg, 0, yBar);
            } else {
                const grad = ctx.createLinearGradient(0, yBar, w, yBar);
                grad.addColorStop(0, strip.fromHex);
                grad.addColorStop(1, strip.toHex);
                ctx.fillStyle = grad;
                ctx.fillRect(0, yBar, w, barH);
            }
        }
    }

    function ensureGradientRendered(state) {
        const canvas = state.gradientCanvas;
        if (!canvas || state.disposed) return;
        const w = canvas.width || CANVAS_WIDTH;
        const h = canvas.height || GRADIENT_HEIGHT;
        if (state.gradientCache &&
            state.gradientCache.w === w &&
            state.gradientCache.h === h &&
            state.gradientCache.dither === state.dither) {
            return;
        }
        drawGradientPattern(canvas, state.dither);
        state.gradientCache = {w, h, dither: state.dither};
    }

    function stopMotion(state) {
        if (state.rafId !== null) {
            if (typeof cancelAnimationFrame === "function") {
                cancelAnimationFrame(state.rafId);
            }
            state.rafId = null;
        }
    }

    function recomputeExpectedMs(state) {
        const n = state.deltaCount;
        if (n < MIN_SAMPLES_FOR_DROP) {
            state.expectedMs = null;
            return;
        }
        const src = state.deltas;
        const scratch = state.deltaScratch;
        for (let i = 0; i < n; i++) {
            scratch[i] = src[i];
        }
        // In-place insertion sort on pre-allocated Float64Array scratch buffer (zero allocations).
        for (let i = 1; i < n; i++) {
            const key = scratch[i];
            let j = i - 1;
            while (j >= 0 && scratch[j] > key) {
                scratch[j + 1] = scratch[j];
                j -= 1;
            }
            scratch[j + 1] = key;
        }
        state.expectedMs = scratch[n >> 1];
    }

    function renderMotionFrame(state) {
        const canvas = state.motionCanvas;
        const ctx = state.motionCtx || getCtx(canvas);
        if (!ctx || !canvas) return;
        state.motionCtx = ctx;
        const w = canvas.width || CANVAS_WIDTH;
        const h = canvas.height || MOTION_HEIGHT;

        ctx.fillStyle = "#0b0f16";
        ctx.fillRect(0, 0, w, h);

        // Subtle reference grid for spotting horizontal stutter or skipping.
        ctx.fillStyle = "#1d2838";
        for (let x = 0; x < w; x += 40) {
            ctx.fillRect(x, 0, 1, h);
        }
        ctx.fillStyle = "#243346";
        ctx.fillRect(0, Math.floor(h * 0.68), w, 1);

        // Primary high-contrast moving bar.
        const barW = 28;
        const positionPx = state.positionPx;
        const wrappedX = ((positionPx % w) + w) % w;
        ctx.fillStyle = "#ffffff";
        ctx.fillRect(Math.round(wrappedX), 10, barW, Math.floor(h * 0.54));
        if (wrappedX + barW > w) {
            ctx.fillRect(0, 10, Math.round(wrappedX + barW - w), Math.floor(h * 0.54));
        }

        // Secondary half-speed accent bar for cadence comparison (kept clear of the flicker patch).
        const slowTrackW = Math.max(40, w - 42);
        const slowW = 14;
        const slowX = (((positionPx * 0.5) % slowTrackW) + slowTrackW) % slowTrackW;
        ctx.fillStyle = "#74dcc6";
        ctx.fillRect(Math.round(slowX), Math.floor(h * 0.74), slowW, 24);
        if (slowX + slowW > slowTrackW) {
            ctx.fillRect(0, Math.floor(h * 0.74), Math.round(slowX + slowW - slowTrackW), 24);
        }

        // Alternating corner block helps spot brightness flicker or missed refreshes (pausable & respects reduced motion).
        if (state.flickerPaused) {
            ctx.fillStyle = "#243346";
            ctx.fillRect(w - 30, h - 24, 22, 16);
            ctx.strokeStyle = "#3a4c60";
            ctx.strokeRect(w - 29.5, h - 23.5, 21, 15);
        } else {
            ctx.fillStyle = state.flickerPhase ? "#d8e6f5" : "#243346";
            ctx.fillRect(w - 30, h - 24, 22, 16);
        }
    }

    function resetMotionStats(state) {
        state.lastTs = null;
        state.lastHudTs = 0;
        state.positionPx = 0;
        state.frameCount = 0;
        state.totalMs = 0;
        state.maxMs = 0;
        state.dropped = 0;
        state.deltaIndex = 0;
        state.deltaCount = 0;
        state.expectedMs = null;
        state.flickerPhase = 0;
        if (state.metricsEl) {
            state.metricsEl.textContent = "Avg interval: \u2014  \u2022  Max: \u2014  \u2022  Est. FPS: \u2014  \u2022  Dropped frames: 0";
        }
        if (state.activeTab === "motion" && state.motionCanvas) {
            renderMotionFrame(state);
        }
    }

    function startMotion(state) {
        stopMotion(state);
        if (state.disposed || state.activeTab !== "motion") return;
        state.lastTs = null;
        renderMotionFrame(state);
        if (document.hidden || typeof requestAnimationFrame !== "function") return;

        const tick = ts => {
            if (state.disposed || state.activeTab !== "motion" ||
                state.motionCanvas?.isConnected === false || document.hidden) {
                state.rafId = null;
                state.lastTs = null;
                return;
            }
            if (state.lastTs !== null) {
                const delta = ts - state.lastTs;
                if (delta > 0 && Number.isFinite(delta)) {
                    if (delta > MAX_FRAME_GAP_MS) {
                        // Discard occlusion/tab-switch/sleep pauses so they do not pollute dropped-frame or max interval metrics.
                        state.lastTs = ts;
                        renderMotionFrame(state);
                        if (!state.disposed && state.activeTab === "motion" && !document.hidden) {
                            state.rafId = requestAnimationFrame(tick);
                        } else {
                            state.rafId = null;
                        }
                        return;
                    }
                    state.frameCount += 1;
                    state.totalMs += delta;
                    if (delta > state.maxMs) state.maxMs = delta;
                    if (delta >= 2 && delta <= 100) {
                        state.deltas[state.deltaIndex] = delta;
                        state.deltaIndex = (state.deltaIndex + 1) % MAX_DELTAS;
                        if (state.deltaCount < MAX_DELTAS) state.deltaCount += 1;
                        if (state.expectedMs === null && state.deltaCount >= MIN_SAMPLES_FOR_DROP) {
                            recomputeExpectedMs(state);
                        }
                    }
                    const expected = state.expectedMs;
                    if (expected !== null && delta > expected * 1.75 && delta > expected + 4) {
                        state.dropped += Math.max(1, Math.round(delta / expected) - 1);
                    }
                    state.positionPx += (delta / 1000) * 320;
                    if (!state.flickerPaused) {
                        state.flickerPhase ^= 1;
                    }
                }
            }
            state.lastTs = ts;
            renderMotionFrame(state);

            if (state.metricsEl && state.frameCount > 0 && ts - state.lastHudTs >= HUD_INTERVAL_MS) {
                state.lastHudTs = ts;
                recomputeExpectedMs(state);
                const avg = state.totalMs / state.frameCount;
                const fps = avg > 0 ? 1000 / avg : 0;
                state.metricsEl.textContent =
                    `Avg interval: ${avg.toFixed(1)} ms  \u2022  Max: ${state.maxMs.toFixed(1)} ms  ` +
                    `\u2022  Est. FPS: ${fps.toFixed(1)}  \u2022  Dropped frames: ${state.dropped}`;
            }

            if (!state.disposed && state.activeTab === "motion" && !document.hidden) {
                state.rafId = requestAnimationFrame(tick);
            } else {
                state.rafId = null;
            }
        };

        state.rafId = requestAnimationFrame(tick);
    }

    function unmount(container) {
        if (!container) return;
        const state = instances.get(container);
        if (state) {
            state.disposed = true;
            stopMotion(state);
            if (state.resizeObserver) {
                try { state.resizeObserver.disconnect(); } catch (_) { /* Ignore observer teardown errors. */ }
                state.resizeObserver = null;
            }
            if (state.onResize && typeof window.removeEventListener === "function") {
                window.removeEventListener("resize", state.onResize);
            }
            if (state.onVisibilityChange && typeof document.removeEventListener === "function") {
                document.removeEventListener("visibilitychange", state.onVisibilityChange);
            }
            instances.delete(container);
        }
        if (typeof container.replaceChildren === "function") {
            container.replaceChildren();
        }
    }

    function mount(container) {
        if (!container) return null;
        unmount(container);

        const prefix = "test-patterns-" + (++mountSeq);
        const reducedMotion = prefersReducedMotion();

        const state = {
            disposed: false,
            activeTab: "chroma",
            dither: false,
            reducedMotion,
            flickerPaused: reducedMotion,
            rafId: null,
            lastTs: null,
            lastHudTs: 0,
            positionPx: 0,
            frameCount: 0,
            totalMs: 0,
            maxMs: 0,
            dropped: 0,
            deltas: new Float64Array(MAX_DELTAS),
            deltaScratch: new Float64Array(MAX_DELTAS),
            deltaIndex: 0,
            deltaCount: 0,
            expectedMs: null,
            flickerPhase: 0,
            panel: null,
            chromaView: null,
            chromaCanvas: null,
            chromaDprNoteEl: null,
            chromaCache: null,
            gradientCanvas: null,
            gradientCache: null,
            motionCanvas: null,
            motionCtx: null,
            metricsEl: null,
            resizeObserver: null,
            onResize: null,
            onVisibilityChange: null,
        };
        instances.set(container, state);

        const panel = el("section", "test-patterns-panel wiz-box");
        panel.setAttribute("aria-label", "Display test patterns");
        state.panel = panel;

        const header = el("div", "test-patterns-head");
        header.append(el("strong", "test-patterns-title", "Visual sanity check patterns"));
        panel.append(header);

        const tablist = el("div", "test-patterns-tabs wiz-chips");
        tablist.setAttribute("role", "tablist");
        tablist.setAttribute("aria-label", "Test patterns");

        const tabButtons = new Map();
        const tabPanels = new Map();

        function selectTab(patternId) {
            if (state.disposed || !tabButtons.has(patternId)) return;
            stopMotion(state);
            state.activeTab = patternId;
            for (const [id, btn] of tabButtons) {
                const active = id === patternId;
                btn.setAttribute("aria-selected", String(active));
                btn.classList.toggle("is-active", active);
                btn.tabIndex = active ? 0 : -1;
            }
            for (const [id, view] of tabPanels) {
                view.hidden = id !== patternId;
            }
            if (patternId === "chroma") {
                ensureChromaRendered(state);
            } else if (patternId === "gradient") {
                ensureGradientRendered(state);
            } else if (patternId === "motion") {
                state.lastTs = null;
                startMotion(state);
            }
        }

        const tabOrder = TABS.map(t => t.id);
        for (const tab of TABS) {
            const btn = el("button", "test-pattern-tab wiz-chip", tab.label);
            btn.type = "button";
            btn.id = `${prefix}-tab-${tab.id}`;
            btn.dataset.pattern = tab.id;
            btn.setAttribute("role", "tab");
            btn.setAttribute("aria-selected", "false");
            btn.setAttribute("aria-controls", `${prefix}-panel-${tab.id}`);
            btn.tabIndex = -1;
            btn.addEventListener("click", () => selectTab(tab.id));
            btn.addEventListener("keydown", event => {
                const idx = tabOrder.indexOf(tab.id);
                let nextIdx = -1;
                if (event.key === "ArrowRight") nextIdx = (idx + 1) % tabOrder.length;
                else if (event.key === "ArrowLeft") nextIdx = (idx - 1 + tabOrder.length) % tabOrder.length;
                else if (event.key === "Home") nextIdx = 0;
                else if (event.key === "End") nextIdx = tabOrder.length - 1;
                if (nextIdx >= 0) {
                    event.preventDefault();
                    const nextId = tabOrder[nextIdx];
                    selectTab(nextId);
                    tabButtons.get(nextId)?.focus();
                }
            });
            tablist.append(btn);
            tabButtons.set(tab.id, btn);
        }
        panel.append(tablist);

        // 1. Chroma 4:4:4 vs 4:2:0 view
        const chromaView = el("div", "test-pattern-view");
        chromaView.id = `${prefix}-panel-chroma`;
        chromaView.setAttribute("role", "tabpanel");
        chromaView.setAttribute("aria-labelledby", `${prefix}-tab-chroma`);
        chromaView.tabIndex = 0;
        chromaView.dataset.patternPanel = "chroma";
        state.chromaView = chromaView;

        const chromaCanvas = el("canvas", "test-pattern-canvas");
        chromaCanvas.width = CANVAS_WIDTH;
        chromaCanvas.height = CHROMA_HEIGHT;
        chromaCanvas.setAttribute("aria-label", "Chroma 4:4:4 versus 4:2:0 1-device-pixel bar and text test pattern");
        state.chromaCanvas = chromaCanvas;

        const chromaDprNote = el("p", "test-pattern-caption wiz-help");
        chromaDprNote.hidden = true;
        state.chromaDprNoteEl = chromaDprNote;

        chromaView.append(
            chromaCanvas,
            el("p", "test-pattern-caption wiz-help", TABS[0].caption),
            chromaDprNote,
        );
        tabPanels.set("chroma", chromaView);
        panel.append(chromaView);

        // 2. Honest 8-bit gradient & banding view
        const gradientView = el("div", "test-pattern-view");
        gradientView.id = `${prefix}-panel-gradient`;
        gradientView.setAttribute("role", "tabpanel");
        gradientView.setAttribute("aria-labelledby", `${prefix}-tab-gradient`);
        gradientView.tabIndex = 0;
        gradientView.dataset.patternPanel = "gradient";
        gradientView.hidden = true;

        const gradControls = el("div", "test-pattern-controls");
        gradControls.append(el("strong", "test-pattern-heading", "Gradient & banding (8-bit canvas)"));
        const ditherLabel = el("label", "test-pattern-toggle wiz-help");
        const ditherCheck = el("input");
        ditherCheck.type = "checkbox";
        ditherCheck.checked = false;
        ditherCheck.addEventListener("change", () => {
            state.dither = ditherCheck.checked;
            ensureGradientRendered(state);
        });
        ditherLabel.append(ditherCheck, " Apply subtle dithering (\u00b11 LSB)");
        gradControls.append(ditherLabel);

        const gradientCanvas = el("canvas", "test-pattern-canvas");
        gradientCanvas.width = CANVAS_WIDTH;
        gradientCanvas.height = GRADIENT_HEIGHT;
        gradientCanvas.setAttribute("aria-label", "8-bit sRGB dark gray and deep blue gradient and banding test pattern");
        state.gradientCanvas = gradientCanvas;
        gradientView.append(gradControls, gradientCanvas, el("p", "test-pattern-caption wiz-help", TABS[1].caption));
        tabPanels.set("gradient", gradientView);
        panel.append(gradientView);

        // 3. Motion & flicker bar view
        const motionView = el("div", "test-pattern-view");
        motionView.id = `${prefix}-panel-motion`;
        motionView.setAttribute("role", "tabpanel");
        motionView.setAttribute("aria-labelledby", `${prefix}-tab-motion`);
        motionView.tabIndex = 0;
        motionView.dataset.patternPanel = "motion";
        motionView.hidden = true;

        const motionControls = el("div", "test-pattern-controls wiz-chips");
        const metrics = el("p", "test-pattern-metrics wiz-help");
        metrics.setAttribute("aria-live", "off");
        state.metricsEl = metrics;

        const flickerBtn = el("button", "mod-btn mod-btn-secondary mod-btn-small test-pattern-flicker-btn");
        flickerBtn.type = "button";
        flickerBtn.dataset.action = "toggle-flicker";
        function syncFlickerButton() {
            if (state.flickerPaused) {
                flickerBtn.textContent = "Resume flicker patch";
                flickerBtn.setAttribute("aria-pressed", "true");
                flickerBtn.title = state.reducedMotion
                    ? "Paused by default for reduced motion. Click to enable the alternating corner flicker patch."
                    : "Corner flicker patch is paused. Click to resume alternating.";
            } else {
                flickerBtn.textContent = "Pause flicker patch";
                flickerBtn.setAttribute("aria-pressed", "false");
                flickerBtn.title = "Pause the alternating corner flicker patch.";
            }
        }
        syncFlickerButton();
        flickerBtn.addEventListener("click", () => {
            state.flickerPaused = !state.flickerPaused;
            syncFlickerButton();
            if (state.activeTab === "motion") {
                renderMotionFrame(state);
            }
        });

        const resetBtn = el("button", "mod-btn mod-btn-secondary mod-btn-small", "Reset counters");
        resetBtn.type = "button";
        resetBtn.addEventListener("click", () => resetMotionStats(state));
        motionControls.append(metrics, flickerBtn, resetBtn);

        const motionCanvas = el("canvas", "test-pattern-canvas");
        motionCanvas.width = CANVAS_WIDTH;
        motionCanvas.height = MOTION_HEIGHT;
        motionCanvas.setAttribute("aria-label", "High-contrast moving bar and flicker test pattern");
        state.motionCanvas = motionCanvas;
        state.motionCtx = getCtx(motionCanvas);
        resetMotionStats(state);

        const motionCaptionText = reducedMotion
            ? TABS[2].caption + " Corner flicker patch starts paused because reduced motion is preferred \u2014 click Resume flicker patch to opt in."
            : TABS[2].caption;
        motionView.append(motionControls, motionCanvas, el("p", "test-pattern-caption wiz-help", motionCaptionText));
        tabPanels.set("motion", motionView);
        panel.append(motionView);

        state.onResize = () => {
            if (state.disposed) return;
            if (state.activeTab === "chroma") {
                ensureChromaRendered(state);
            } else if (state.activeTab === "gradient") {
                ensureGradientRendered(state);
            }
        };
        if (typeof ResizeObserver === "function") {
            try {
                state.resizeObserver = new ResizeObserver(state.onResize);
                state.resizeObserver.observe(panel);
            } catch (_) {
                state.resizeObserver = null;
            }
        }
        if (typeof window.addEventListener === "function") {
            window.addEventListener("resize", state.onResize);
        }

        state.onVisibilityChange = () => {
            if (state.disposed) return;
            if (document.hidden) {
                stopMotion(state);
                state.lastTs = null;
                return;
            }
            state.lastTs = null;
            if (state.activeTab === "motion" && state.motionCanvas?.isConnected !== false) {
                startMotion(state);
            }
        };
        if (typeof document.addEventListener === "function") {
            document.addEventListener("visibilitychange", state.onVisibilityChange);
        }

        container.append(panel);
        selectTab("chroma");

        return Object.freeze({
            selectTab,
            unmount: () => unmount(container),
        });
    }

    api.testPatterns = Object.freeze({
        mount,
        unmount,
    });
})();
