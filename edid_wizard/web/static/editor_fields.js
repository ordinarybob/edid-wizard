/* Native, typed controls for the shared operation catalog. */
(() => {
    "use strict";

    const shell = window.EDIDWIZ = window.EDIDWIZ || {};
    const node = (tag, attrs = {}, ...items) => {
        const el = document.createElement(tag);
        for (const [key, value] of Object.entries(attrs)) {
            if (value == null) continue;
            if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
            else if (key === "class") el.className = value;
            else if (key in el && !key.startsWith("aria")) el[key] = value;
            else el.setAttribute(key, value);
        }
        for (const item of items) if (item != null) el.append(item);
        return el;
    };
    const pictureAspects = Object.freeze(["1:1","5:4","4:3","15:9","16:9","16:10","64:27","256:135"]);
    const MAX_HDR_LUM = 50 * 2 ** (255 / 32);
    const option = (value, label) => node("option", {value: String(value)}, label);
    const button = (text, click, cls = "ew-button") => node("button", {type: "button", class: cls, onclick: click}, text);
    const hint = text => node("p", {class: "ew-hint"}, text);
    const choices = (options, initial) => {
        const input = node("select");
        for (const [value, title] of options) input.append(option(value, title));
        if (initial != null) input.value = String(initial);
        return input;
    };
    const labelled = (label, input, tooltipKey = null) => {
        const cleanLabel = label.replace(/ \*$/, "");
        if (!input.getAttribute("aria-label")) input.setAttribute("aria-label", cleanLabel);
        if (tooltipKey) attachTooltip(input, tooltipKey);
        return node("label", {class: "ew-field"}, node("span", {}, label), input);
    };
    const TOOLTIP_MAP = {
        scdc_present: "scdc",
        address: "physical_address",
        profile: "audio_format_profile",
        format_code_extension: "audio_format_code_ext",
        vrr_min_hz: "vrr_min",
        vrr_max_hz: "vrr_max",
        max_tmds_character_rate_mhz: "max_tmds_char_rate",
        dsc_max_chunk_kb: "dsc_max_chunk",
        dsc_max_chunk_kib: "dsc_max_chunk",
        dsc_max_slices_code: "dsc_max_slices",
        h_sync_polarity: "h_sync_polarity",
        v_sync_polarity: "v_sync_polarity",
        max_luminance_cd_m2: "hdr_max_lum",
        max_frame_avg_luminance_cd_m2: "hdr_max_avg_lum",
        min_luminance_cd_m2: "hdr_min_lum",
        metadata_type1: "hdr_metadata_type1",
        fapa_start_location: "fapa",
        rate_mhz: "max_tmds_char_rate",
        slices: "dsc_max_slices",
        chunk_kb: "dsc_max_chunk",
        rate: "dsc_frl_rate",
        min_v_rate_hz: "min_v_rate_hz",
        max_v_rate_hz: "max_v_rate_hz",
        min_h_rate_khz: "min_h_rate_khz",
        max_h_rate_khz: "max_h_rate_khz",
        max_pixel_clock_mhz: "max_pixel_clock_mhz",
        screen_width_cm: "screen_width_cm",
        screen_height_cm: "screen_height_cm",
    };
    function tooltipKeyFor(name, op = "") {
        const tips = window.TOOLTIPS;
        if (!tips || !name) return null;
        if (op === "set_vrr_range" && name === "min_hz") return Object.hasOwn(tips, "vrr_min") ? "vrr_min" : null;
        if (op === "set_vrr_range" && name === "max_hz") return Object.hasOwn(tips, "vrr_max") ? "vrr_max" : null;
        if (op === "set_vrr_goal" && name === "min_hz") return Object.hasOwn(tips, "vrr_goal_min") ? "vrr_goal_min" : null;
        if (op === "set_vrr_goal" && name === "max_hz") return Object.hasOwn(tips, "vrr_goal_max") ? "vrr_goal_max" : null;
        if (op === "cap_refresh" && name === "max_hz") return Object.hasOwn(tips, "refresh_cap") ? "refresh_cap" : null;
        if (op === "set_monitor_name" && name === "name") return Object.hasOwn(tips, "monitor_name") ? "monitor_name" : null;
        if (["program_timing", "set_cta_type7", "set_displayid_timing", "set_displayid_compact_timing", "set_detailed_timing"].includes(op)) {
            if (name === "width" || name === "h_active") return Object.hasOwn(tips, "dtd_h_active") ? "dtd_h_active" : null;
            if (name === "height" || name === "v_active") return Object.hasOwn(tips, "dtd_v_active") ? "dtd_v_active" : null;
        }
        const candidate = TOOLTIP_MAP[name] || name;
        return Object.hasOwn(tips, candidate) ? candidate : null;
    }
    function attachTooltip(control, name, op = "") {
        if (!control || control.dataset?.tooltipKey) return control;
        const key = tooltipKeyFor(name, op);
        if (key) control.dataset.tooltipKey = key;
        return control;
    }
    function friendlyValidationMessage(control, label = "This field") {
        const clean = label.replace(/ \*$/, "");
        const v = control?.validity;
        if (!v) return clean + " needs a valid value.";
        const unit = control.dataset?.unit ? " " + control.dataset.unit : "";
        const lo = control.min !== "" && control.min != null ? control.min : null;
        const hi = control.max !== "" && control.max != null ? control.max : null;
        const step = control.step && control.step !== "any" ? control.step : null;
        if (v.customError && control.validationMessage) return control.validationMessage;
        if (v.valueMissing) return clean + " is required.";
        if (v.badInput) return clean + " needs a valid number" + (unit ? " in" + unit : "") + ".";
        if (v.rangeUnderflow && lo != null) {
            return clean + " must be at least " + lo + unit + (hi != null ? " (allowed range: " + lo + "–" + hi + unit + ")" : "") + ".";
        }
        if (v.rangeOverflow && hi != null) {
            return clean + " must be at most " + hi + unit + (lo != null ? " (allowed range: " + lo + "–" + hi + unit + ")" : "") + ".";
        }
        if (v.stepMismatch && step != null) {
            return clean + " must increase in steps of " + step + unit + (lo != null && hi != null ? " (between " + lo + " and " + hi + unit + ")" : "") + ".";
        }
        if (v.tooShort && control.minLength > 0) return clean + " must be at least " + control.minLength + " characters.";
        if (v.tooLong && control.maxLength > 0) return clean + " must be at most " + control.maxLength + " characters.";
        if (v.patternMismatch) return control.dataset?.hint || (clean + " is not in the expected format.");
        if (v.typeMismatch) return clean + " is not in the expected format.";
        return clean + " needs a valid value" + (lo != null && hi != null ? " between " + lo + " and " + hi + unit : "") + ".";
    }
    function cruDetails(summary, ...items) {
        return node("details", {class: "ew-details ew-cru-details"}, node("summary", {}, summary), ...items);
    }
    function parseProductCode(raw) {
        const str = raw.trim();
        if (!str) return {empty: true, value: null};
        if (/^0x[\da-f]+$/i.test(str)) {
            const n = parseInt(str, 16);
            return n >= 0 && n <= 0xFFFF ? {value: n, format: "hex"} : {error: "Hex product ID must be between 0x0000 and 0xFFFF."};
        }
        if (/^\d+$/.test(str)) {
            const n = Number(str);
            return Number.isSafeInteger(n) && n >= 0 && n <= 65535 ? {value: n, format: "dec"} : {error: "Product code must be between 0 and 65535 (or 0x0000–0xFFFF)."};
        }
        if (/^[\da-f]{4}$/i.test(str) && /[a-f]/i.test(str)) {
            return {error: "Prefix hexadecimal IDs with 0x (for example 0x" + str.toUpperCase() + "), or enter decimal 0–65535."};
        }
        return {error: "Enter a whole number from 0 to 65535, or a 0x hexadecimal value such as 0x1234."};
    }
    function productCodeField(initialValue, {label = "Product code", tooltipKey = "product_code", required = false, fieldName = "product_code", placeholder = null} = {}) {
        const input = node("input", {
            type: "text", autocomplete: "off", spellcheck: false,
            placeholder: placeholder ?? (required ? "0–65535 or 0x1234" : "Leave unchanged"),
            value: initialValue ?? "",
        });
        input.dataset.field = fieldName;
        input.dataset.hint = "Enter 0–65535 (decimal) or 0x0000–0xFFFF (hexadecimal).";
        const preview = node("small", {class: "ew-hint", "aria-live": "polite"});
        const refresh = () => {
            const parsed = parseProductCode(input.value);
            if (parsed.empty) {
                preview.textContent = "Accepts decimal (0–65535) or 0x hex (0x0000–0xFFFF).";
            } else if (parsed.error) {
                preview.textContent = parsed.error;
            } else {
                const hex = "0x" + parsed.value.toString(16).toUpperCase().padStart(4, "0");
                preview.textContent = parsed.format === "hex" ?
                    "Hex " + hex + " · Decimal " + parsed.value :
                    "Decimal " + parsed.value + " · Hex " + hex;
            }
        };
        input.addEventListener("input", refresh);
        refresh();
        const el = labelled(label + (required ? " *" : ""), input, tooltipKey);
        el.append(preview);
        return {
            el, control: input,
            read: () => {
                const parsed = parseProductCode(input.value);
                if (parsed.empty) {
                    if (required) invalid(input, label + " is required (enter 0–65535 or 0x0000–0xFFFF).");
                    return undefined;
                }
                if (parsed.error) invalid(input, parsed.error);
                return parsed.value;
            },
        };
    }
    function parsePhysicalAddressParts(raw) {
        const str = raw.trim();
        if (!str) return {empty: true};
        const parts = str.split(".");
        if (parts.length !== 4) return {error: "Enter four dot-separated numbers like 1.0.0.0 (each 0–15 or hex A–F)."};
        const nums = [];
        for (let i = 0; i < 4; i++) {
            const p = parts[i].trim();
            let v = NaN;
            if (/^\d+$/.test(p)) v = Number(p);
            else if (/^[a-f]$/i.test(p)) v = parseInt(p, 16);
            if (!Number.isInteger(v) || v < 0 || v > 15) {
                return {error: "Component " + (i + 1) + " must be 0–15 (decimal) or a single hex digit A–F."};
            }
            nums.push(v);
        }
        return {values: nums, normalized: nums.join("."), hex: nums.map(n => n.toString(16).toUpperCase()).join(".")};
    }
    function parsePhysicalAddress(control, required = true) {
        const parsed = parsePhysicalAddressParts(control.value);
        if (parsed.empty) {
            if (required) invalid(control, "Physical address is required (for example 1.0.0.0).");
            return undefined;
        }
        if (parsed.error) invalid(control, parsed.error);
        return parsed.normalized;
    }
    function validateAscii(control, label, minLen, maxLen, {requireAscii = true, maxUtf8Bytes = null} = {}) {
        const str = control.value;
        if (str.length < minLen) invalid(control, label + " must be at least " + minLen + " character" + (minLen === 1 ? "" : "s") + ".");
        if (maxLen != null && str.length > maxLen) invalid(control, label + " must be at most " + maxLen + " characters.");
        if (requireAscii && /[^\x20-\x7e]/.test(str)) {
            invalid(control, label + " must use printable ASCII characters only (letters, numbers, spaces, and standard punctuation).");
        }
        if (!requireAscii && /[\x00-\x1f\x7f]/.test(str)) {
            invalid(control, label + " must contain printable characters only.");
        }
        if (maxUtf8Bytes != null && new TextEncoder().encode(str).length > maxUtf8Bytes) {
            invalid(control, label + " exceeds the " + maxUtf8Bytes + "-byte UTF-8 limit.");
        }
        return str;
    }
    function formatHexOui(value) {
        if (value == null || !Number.isInteger(value) || value < 0 || value > 0xFFFFFF) return "";
        return value.toString(16).toUpperCase().padStart(6, "0").match(/../g).join("-");
    }
    function parseHexOui(control, required = false) {
        const raw = control.value.trim().replace(/^0x/i, "").replace(/[-\s:]/g, "");
        if (!raw) {
            if (required) invalid(control, "Enter a 6-digit hexadecimal IEEE OUI (for example 00-0C-03).");
            return null;
        }
        if (!/^[0-9a-f]{6}$/i.test(raw)) {
            invalid(control, "IEEE OUI must be exactly 6 hexadecimal digits (for example 00-0C-03 or 000C03).");
        }
        return parseInt(raw, 16);
    }
    function validateHfVrr(minVal, maxVal, minControl, maxControl) {
        if (minVal < 0 || minVal > 48) invalid(minControl, "Minimum VRR must be 0 (off) or 1–48 Hz.");
        if (maxVal < 0 || maxVal > 1023) invalid(maxControl, "Maximum VRR must be 0 (follows active mode) or 100–1023 Hz.");
        if (maxVal > 0 && minVal === 0) invalid(minControl, "Maximum VRR requires Minimum VRR to be 1–48 Hz. Set both to 0 to disable VRR.");
        if (maxVal > 0 && maxVal < 100) invalid(maxControl, "Maximum VRR cannot be " + maxVal + " Hz. Enter 0 (follows active mode) or 100–1023 Hz.");
        if (maxVal > 0 && maxVal < minVal) invalid(minControl, "Minimum VRR (" + minVal + " Hz) must not exceed Maximum VRR (" + maxVal + " Hz).");
    }
    function validateForumTmds(value, control, allowUnassigned = false) {
        if (value < 0 || value % 5 !== 0) invalid(control, "TMDS character rate must be a non-negative multiple of 5 MHz (0, or 345–600 MHz).");
        if (allowUnassigned) {
            if (value > 1275) invalid(control, "TMDS character rate must be 0–1275 MHz in 5 MHz steps (offline draft limit).");
            return value;
        }
        if (value > 600) invalid(control, "TMDS character rate must be 0 or 345–600 MHz in 5 MHz steps.");
        if (value > 0 && value <= 340) {
            invalid(control, "TMDS character rate " + value + " MHz is invalid here. Enter 0 for legacy ≤340 MHz TMDS, or 345–600 MHz in 5 MHz steps.");
        }
        return value;
    }
    function validateLegacyTmds(value, control, allowUnassigned = false) {
        const hi = allowUnassigned ? 1275 : 340;
        if (value < 0 || value > hi || value % 5 !== 0) {
            invalid(control, "TMDS clock must be 0–" + hi + " MHz in 5 MHz steps.");
        }
        return value;
    }
    const TIMING_METHOD_GROUPS = [
        ["Recommended", ["auto", "cvt-rb2", "cvt-rb3"]],
        ["Automatic", ["automatic-pc", "automatic-hdtv", "automatic-crt", "native-pc", "native-hdtv"]],
        ["Standard formulas", ["cvt", "cvt-rb", "gtf", "cvt-standard", "cvt-rb-standard", "cvt-rb2-standard", "gtf-standard"]],
        ["Exact & manual", ["exact", "exact-reduced", "exact-crt", "manual", "manual-vtotal"]],
    ];
    function groupedMethodSelect(methods, initial) {
        const select = node("select");
        const used = new Set();
        for (const [heading, keys] of TIMING_METHOD_GROUPS) {
            const present = keys.filter(key => Object.hasOwn(methods, key));
            if (!present.length) continue;
            const group = node("optgroup", {label: heading});
            for (const key of present) {
                used.add(key);
                group.append(option(key, methods[key]));
            }
            select.append(group);
        }
        const rest = Object.keys(methods).filter(key => !used.has(key));
        if (rest.length) {
            const other = node("optgroup", {label: "Other"});
            for (const key of rest) other.append(option(key, methods[key]));
            select.append(other);
        }
        if (initial != null) select.value = String(initial);
        return select;
    }
    const VIDEO_SEARCH_ALIASES = {
        "4k": ["3840×2160", "4096×2160"],
        "uhd": ["3840×2160"],
        "dci": ["4096×2160"],
        "2160p": ["×2160p"],
        "2160": ["×2160"],
        "1440p": ["2560×1440"],
        "qhd": ["2560×1440"],
        "2k": ["2048×1080", "2560×1440"],
        "1080p": ["1920×1080p"],
        "fhd": ["1920×1080p"],
        "1080i": ["1920×1080i"],
        "720p": ["1280×720p"],
        "hd": ["1280×720"],
        "576p": ["720×576p"],
        "480p": ["720×480p", "640×480p"],
        "sd": ["720×480", "720×576", "640×480"],
        "hdr": ["3840×2160", "4096×2160", "7680×4320"],
        "8k": ["7680×4320"],
    };
    function filterVideoModes(modes, rawQuery) {
        const text = String(rawQuery || "").toLowerCase().replaceAll("x", "×").trim();
        if (!text) return modes;
        const compact = text.replace(/\s+/g, "");
        const aliasTerms = VIDEO_SEARCH_ALIASES[compact];
        return modes.filter(item => {
            const hay = (typeof item === "string" ? item : item.name || item.label || "").toLowerCase().replace(/\s+/g, "");
            if (hay.includes(compact)) return true;
            if (aliasTerms && aliasTerms.some(term => hay.includes(term.toLowerCase()))) return true;
            return false;
        });
    }
    function liveTimingSummary(readValues) {
        const el = node("div", {class: "ew-hint ew-live-timing ew-wide", role: "status", "aria-live": "polite"});
        const update = () => {
            const v = readValues();
            if (!v || !Number.isFinite(v.hActive) || !Number.isFinite(v.vActive) || v.hActive <= 0 || v.vActive <= 0) {
                el.textContent = "Enter resolution and blanking counts to see live totals and refresh rates.";
                return;
            }
            const hBlank = Number.isFinite(v.hBlank) ? v.hBlank : NaN;
            const vBlank = Number.isFinite(v.vBlank) ? v.vBlank : NaN;
            const hTotal = Number.isFinite(hBlank) ? v.hActive + hBlank : NaN;
            const vTotal = Number.isFinite(vBlank) ? v.vActive + vBlank : NaN;
            const parts = [];
            if (Number.isFinite(hTotal) && Number.isFinite(vTotal)) {
                parts.push("Total " + hTotal + " × " + vTotal + (v.interlaced ? " (per field vertical)" : ""));
            }
            if (Number.isFinite(v.hFront) && Number.isFinite(v.hSync) && Number.isFinite(hBlank)) {
                const hBack = hBlank - v.hFront - v.hSync;
                parts.push("H back porch " + hBack + " px");
                if (hBack < 0) parts.push("⚠ H front porch + sync exceeds H blanking");
            }
            if (Number.isFinite(v.vFront) && Number.isFinite(v.vSync) && Number.isFinite(vBlank)) {
                const vBack = vBlank - v.vFront - v.vSync;
                parts.push("V back porch " + vBack + " lines" + (v.interlaced ? " (per field)" : ""));
                if (vBack < 0) parts.push("⚠ V front porch + sync exceeds V blanking");
            }
            if (Number.isFinite(v.clockKhz) && v.clockKhz > 0 && Number.isFinite(hTotal) && hTotal > 0) {
                const hKhz = v.clockKhz / hTotal;
                parts.push("H rate " + hKhz.toFixed(3) + " kHz");
                if (Number.isFinite(vTotal) && vTotal > 0) {
                    const mult = v.interlaced ? 2 : 1;
                    const vHz = (v.clockKhz * 1000 * mult) / (hTotal * vTotal);
                    parts.push((v.interlaced ? "Field rate " : "Refresh ") + vHz.toFixed(3) + " Hz" +
                        (v.interlaced ? " (" + (vHz / 2).toFixed(3) + " Hz frame)" : ""));
                }
            }
            if (v.interlaced && v.vActive % 2 === 1) parts.push("⚠ Interlaced active lines must be even");
            el.textContent = parts.join(" · ");
        };
        return {el, update};
    }
    function collectRegularSvds(doc) {
        const list = [];
        const walk = records => {
            for (const r of records || []) {
                if (r.tag !== 2) continue;
                if (Array.isArray(r.decoded) && r.decoded.length) {
                    for (const item of r.decoded) list.push({vic: item.vic, native: Boolean(item.native)});
                } else if (typeof r.payload === "string") {
                    for (let i = 0; i + 1 < r.payload.length; i += 2) {
                        const b = parseInt(r.payload.slice(i, i + 2), 16);
                        const native = b >= 129 && b <= 192;
                        list.push({vic: native ? b - 128 : b, native});
                    }
                }
            }
        };
        for (const ext of doc?.extensions || []) {
            if (ext.tag === 2) walk(ext.records);
            else if (ext.tag === 0x70) {
                for (const r of ext.records || []) {
                    if (r.tag === 0x81) walk(r.children);
                }
            }
        }
        return list;
    }
    function collectVideoReferences(doc, catalog) {
        const refs = [];
        const seen = new Set();
        const add = (code, label) => {
            if (!seen.has(code)) { seen.add(code); refs.push([code, label]); }
        };
        const modeText = vic => {
            const m = catalog?.cta_modes?.[vic];
            return m ? m.width + " × " + m.height + (m.interlaced ? "i " : "p ") + m.refresh_hz + " Hz" : "CTA mode";
        };
        const walkVics = records => {
            for (const r of records || []) {
                const isReg = r.tag === 2;
                const is420 = r.tag === 7 && typeof r.payload === "string" && r.payload.toLowerCase().startsWith("0e");
                if (!isReg && !is420) continue;
                if (Array.isArray(r.decoded)) {
                    for (const item of r.decoded) {
                        if (catalog?.cta_modes?.[item.vic]) {
                            add(item.vic, "VIC " + item.vic + " · " + modeText(item.vic) + (is420 ? " (4:2:0 only)" : ""));
                        }
                    }
                }
            }
        };
        let dtdCount = (doc?.base?.detailed_timings || []).length;
        let vtdbCount = 0;
        let firstVfd = null;
        let hasType8 = false;
        const walkAux = records => {
            for (const r of records || []) {
                if (r.tag === 7 && typeof r.payload === "string") {
                    const tagHex = r.payload.slice(0, 2).toLowerCase();
                    if ((tagHex === "22" || tagHex === "2a") && Array.isArray(r.decoded)) vtdbCount += r.decoded.length;
                    if (tagHex === "23" && !hasType8 && Array.isArray(r.decoded) && r.decoded.length) hasType8 = true;
                }
                if (r.tag === 6 && !firstVfd && r.decoded?.descriptors) firstVfd = r.decoded.descriptors;
            }
        };
        for (const ext of doc?.extensions || []) {
            if (ext.tag === 2) {
                const recs = ext.decoded?.records || ext.records;
                walkVics(recs);
                walkAux(recs);
                dtdCount += (ext.decoded?.detailed_timings || []).length;
            } else if (ext.tag === 0x70) {
                const nested = ext.decoded?.nested_cta_records;
                if (nested) {
                    walkVics(nested);
                    walkAux(nested);
                } else {
                    for (const r of ext.records || []) {
                        if (r.tag === 0x81) { walkVics(r.children); walkAux(r.children); }
                    }
                }
            }
        }
        for (let i = 0; i < Math.min(16, dtdCount); i++) {
            add(129 + i, (129 + i) + " · Detailed timing #" + (i + 1));
        }
        for (let i = 0; i < Math.min(16, vtdbCount); i++) {
            add(145 + i, (145 + i) + " · CTA Type VII/X timing #" + (i + 1));
        }
        if (firstVfd && firstVfd.length) {
            const firstFmt = firstVfd[0];
            const rates = Array.isArray(firstFmt.rates) ? firstFmt.rates : [];
            const fmtInfo = (catalog?.video_formats || []).find(f => f.rid === firstFmt.rid);
            const fmtName = fmtInfo ? fmtInfo.width + " × " + fmtInfo.height : "RID " + firstFmt.rid;
            for (let i = 0; i < Math.min(15, rates.length); i++) {
                add(161 + i, (161 + i) + " · " + fmtName + " · " + rates[i] + " Hz");
            }
        }
        if (hasType8) add(254, "254 · First CTA Type VIII DMT timing");
        return refs;
    }
    function invalid(control, message) {
        control.setAttribute("aria-invalid", "true");
        control.focus();
        throw new Error(message);
    }
    // A sibling can resolve an incomplete tuple or choose the other plan source.
    function clearGroupError(event) {
        event.currentTarget.querySelector("[aria-invalid]")?.removeAttribute("aria-invalid");
    }
    function numeric(control, integer, label) {
        const raw = control.value.trim();
        const valid = integer ? /^-?\d+$/ : /^-?(?:\d+(?:\.\d*)?|\.\d+)(?:e[-+]?\d+)?$/i;
        const number = Number(raw);
        if (!valid.test(raw) || !Number.isFinite(number) || (integer && !Number.isSafeInteger(number))) {
            const unit = control.dataset?.unit ? " in " + control.dataset.unit : "";
            invalid(control, label + (integer ? " needs a whole number" : " needs a finite number") + unit + ".");
        }
        return number;
    }

    const words = {
        hdmi: "HDMI", hdr: "HDR", dsc: "DSC", vrr: "VRR", frl: "FRL", allm: "ALLM", fapa: "FAPA",
        cta: "CTA", dtd: "DTD", displayid: "DisplayID", freesync: "FreeSync", vics: "VICs", vic: "VIC",
        iii: "III", ycbcr420: "YCbCr 4:2:0", ycbcr444: "YCbCr 4:4:4", ycbcr422: "YCbCr 4:2:2",
        y420: "YCbCr 4:2:0", tmds: "TMDS", dmt: "DMT", srgb: "sRGB", cvt: "CVT", dci: "DCI",
        gtf: "GTF", dm: "DM", qms: "QMS", fva: "FVA", eotf: "EOTF", pq: "PQ", hlg: "HLG",
        sdr: "SDR", h: "Horizontal", v: "Vertical", ddc: "DDC", rgb: "RGB", scdc: "SCDC",
        bt2020: "BT.2020", cycc: "cYCC", dpms: "DPMS", dvc: "DVC", dfp: "DFP", 
        ictcp: "ICtCp", bpc: "bpc", mhz: "(MHz)", khz: "(kHz)", hz: "(Hz)", um: "(µm)", us: "(µs)",
        mm: "(mm)", ms: "(ms)", cm: "(cm)", kbps: "(kb/s)", id: "ID", ycc: "YCC", mvrr: "MVRR",
    };
    function pretty(name) {
        const text = name.split("_").map(w => words[w] || w).join(" ");
        return text.charAt(0).toUpperCase() + text.slice(1);
    }
    const titles = {
        set_cta_type7: "Type VII detailed timing", set_cta_type8: "Type VIII timing codes",
        set_cta_type10: "Type X formula timing", set_video_formats: "Video formats and optimized timings",
        set_y420_video_modes: "4:2:0-only TV resolutions", set_y420_capability_map: "4:2:0 capability map",
        set_displayid_brightness: "SDR brightness range",
        set_displayid_codes: "DisplayID resolution codes", set_displayid_range: "DisplayID timing range",
        set_displayid_interface: "Interface capabilities", set_displayid_adaptive_sync: "Adaptive-Sync", 
        set_hdr10_plus: "HDR10+ metadata", set_dolby_audio: "Dolby audio capabilities",
        set_infoframes: "InfoFrame priorities", set_display_device: "VESA display device",
        set_display_transfer: "VESA transfer curve",
        set_hdr_static: "Static HDR metadata", set_hdr_dynamic: "Dynamic HDR metadata",
        set_hdmi_vics: "HDMI resolutions", set_video_mode: "TV resolution",
        set_established_timings: "Established resolutions", set_standard_timings: "Standard resolutions",
        set_established_timings_iii: "Established timings III", set_cvt_timings: "CVT codes",
        set_display_range_limits: "Frequency limits", set_base_features: "Display properties",
        set_displayid_parameters: "DisplayID parameters", set_video_preferences: "Video preference order",
        set_dsc_1p2: "Display stream compression 1.2", set_hdmi_3d: "HDMI 3D layouts",
        program_timing: "Detailed resolution", copy_resolutions: "Copy resolutions from a file",
        add_resolution_preset: "Detailed resolution preset", insert_cta_block: "Insert CTA extension",
        add_hdmi_forum: "Add HDMI Forum capabilities", set_hdmi_forum_features: "HDMI Forum features",
        set_displayid_product_identity: "DisplayID product", set_displayid_tiled_topology: "Tiled display layout",
        set_extension_override: "HDMI Forum extension count override", set_block_map: "Extension block map",
        set_dsc_max_chunk_bytes: "Maximum DSC chunk", set_allm: "Auto low-latency mode (ALLM)",
        set_cta_header: "Shared CTA header", set_speaker_allocation: "Speaker setup",
        add_localized_table: "Add localized text", set_localized_strings: "Edit localized text",
        remove_localized_table: "Remove localized text",
        set_display_color_management: "Display color management",
        set_display_text: "Display text descriptor", set_monitor_serial: "Serial text descriptor",
        set_vrr_goal: "Limit variable refresh", cap_refresh: "Limit refresh rate",
        limit_color_depth: "Limit input color depth",
    };
    const title = operation => titles[operation] || pretty(operation.replace(/^set_/, ""));
    const labels = {
        max_luminance_cd_m2: "Peak brightness (cd/m²)", max_frame_avg_luminance_cd_m2: "Frame average (cd/m²)",
        min_luminance_cd_m2: "Black level (cd/m²)", srgb_default: "Use sRGB by default",
        language: "Language (3 letters)", country: "Country (numeric code)", encoding: "Text encoding",
        element: "Value", format_code_extension: "Extended audio format", chunk_kb: "Chunk size (KiB)",
        sample_rates_khz: "Sample rates (kHz)", record_index: "Data block number", index: "List position",
        h_active: "Width (pixels)", v_active: "Active lines", bit_depths: "Sample sizes (bits)",
        h_sync_positive: "Positive H sync", v_sync_positive: "Positive V sync",
        v_front_porch: "Vertical front porch", h_front_porch: "Horizontal front porch",
        h_blank: "Horizontal blanking", v_blank: "Vertical blanking",
        min_vblank_us: "Requested vertical blanking (µs)", early_vsync: "Early vertical sync",
        eotf_pq: "PQ (SMPTE ST 2084)", eotf_hlg: "Hybrid Log-Gamma", eotf_hdr: "Traditional HDR",
        eotf_sdr: "Traditional SDR", metadata_type1: "Static metadata type 1",
        dci_p3: "P3 with D65 and DCI white points", ictcp: "ICtCp (requires PQ or HLG)",
        qs: "Selectable RGB range", qy: "Selectable YCbCr range",
        ce_overunderscan: "TV scan behavior", it_overunderscan: "PC scan behavior",
        pt_overunderscan: "Preferred scan behavior", timing_support: "Timing formula",
        native_dtds: "Native detailed timings", svd_indices: "TV resolutions supporting YCbCr 4:2:0 (1-based)",
        create: "Create a new record", new_frl_rate: "Link rate", wire: "Full record including header (hex)",
        source: "Import source file", formula_data: "Seven formula bytes (hex)",
        allow_420: "Allow 4:2:0", include: "Include latency", include_interlaced: "Include interlaced latency",
        references: "Short video references, in order", reference: "Short video reference",
        additional_vsifs: "Additional vendor InfoFrames", infoframe_type: "InfoFrame type",
        oui: "IEEE OUI (6 hex digits)", flags_hex: "Extra data (hex)", md0: "Gamut metadata profile 0",
        md1: "Reserved metadata bit MD1", md2: "Reserved metadata bit MD2", md3: "Reserved metadata bit MD3",
        frame_length_960: "960-sample frames", frame_length_1024: "1,024-sample frames",
        explicit_mps: "Explicit MPEG Surround signaling", system_h: "22.2-channel System H",
        low_complexity: "Low Complexity profile", baseline: "Baseline profile",
        tpls_tprs: "Top left / right surround (legacy)", mat_pcm_48_only: "MAT PCM limited to 48 kHz",
        interface_code: "Interface type", links: "Link count or analog subtype",
        color_eotf_flags: "Color and EOTF flags", color_combinations: "Color / EOTF combinations",
        min_sdr_luminance: "Minimum SDR (cd/m²)", max_suggested_sdr_luminance: "Suggested maximum SDR (cd/m²)",
        max_boost_sdr_luminance: "Maximum SDR boost (cd/m²)",
        clear_luminance: "Clear all native luminance values", max_luminance: "Full-screen maximum (cd/m²)",
        peak_luminance: "10% window maximum (cd/m²)", min_luminance: "Native minimum (cd/m²)",
        minimum_420_khz: "4:2:0 threshold (kHz)", audio_flags: "Audio sample rate flags",
        aspect_code: "Aspect ratio", alternate_rate: "Also support the 1000/1001 rate", image_size_mm: "Image height (mm)",
        adaptive_vtotal: "Variable vertical total", increase_ms: "Increase time (ms)", decrease_ms: "Decrease time (ms)",
        points: "10-bit sample values", analog_level: "Analog input and sync level",
        max_bpc: "Bits per component", enabled: "Enabled", destination: "Destination position",
        fl_fr: "Front left / right", lfe: "Low-frequency effects (subwoofer 1)", fc: "Front center",
        bl_br: "Back left / right (rear pair)", bc: "Back center", flc_frc: "Front left / right of center",
        rlc_rrc: "Rear left / right of center (legacy back alias)", flw_frw: "Front left / right wide",
        tpfl_tpfr: "Top front left / right", tpc: "Top center", tpfc: "Top front center",
        ls_rs: "Left / right surround", lfe2: "Second subwoofer (LFE 2)", tpbc: "Top back center",
        sil_sir: "Side left / right", tpsil_tpsir: "Top side left / right", tpbl_tpbr: "Top back left / right",
        btfc: "Bottom front center", btfl_btfr: "Bottom front left / right",
        xvycc601: "xvYCC 601", xvycc709: "xvYCC 709", sycc601: "sYCC 601", opycc601: "opYCC 601 (Adobe)",
        oprgb: "opRGB (Adobe RGB)", bt2020_cycc: "BT.2020 constant-luminance YCbCr",
        bt2020_ycc: "BT.2020 YCbCr", bt2020_rgb: "BT.2020 RGB",
        default_rgb: "Default RGB (unflagged)", srgb: "sRGB",
        h_image_size_mm: "Image width (mm)", v_image_size_mm: "Image height (mm)",
        digital_bit_depth: "Color depth", preferred_timing_native: "First timing is native",
        model_year: "Model year", native_color_depth: "Native panel depth", gamma_unspecified: "Omit gamma",
        all_modes: "All TV resolutions", rgb_444_depth: "RGB / 4:4:4 depth", video_optimized: "1000/1001 rate",
        dsc_1p2: "DSC 1.2a", speaker_mask: "Speaker bit mask", display_position: "Display position",
        dc_30bit: "30-bit deep color (10 bpc)",
        dc_36bit: "36-bit deep color (12 bpc)",
        dc_48bit: "48-bit deep color (16 bpc)",
        dc_y444: "Deep color for YCbCr 4:4:4",
        supports_ai: "Supports ACP/ISRC",
        dual_link_dvi: "Supports dual-link DVI",
        rr_capable: "SCDC read requests",
        color_content_bpc: "Content bit-depth indication",
        scramble_low_rates: "Scrambling at or below 340 Mcsc",
        osd_disparity: "3D OSD disparity",
        uhd_vic: "UHD VIC",
        dc_420_30bit: "4:2:0 deep color (10 bpc)",
        dc_420_36bit: "4:2:0 deep color (12 bpc)",
        dc_420_48bit: "4:2:0 deep color (16 bpc)",
        fapa: "FAPA start location",
        fapa_end_extended: "Extended FAPA end",
        negative_mvrr: "Negative M VRR",
        fva: "Fast Vactive (FVA)",
        allm: "Auto low-latency mode (ALLM)",
        dsc_native_420: "DSC native 4:2:0",
        dsc_all_bpp: "DSC all bpp",
        dsc_10bpc: "DSC 10 bpc",
        dsc_12bpc: "DSC 12 bpc",
        dsc_16bpc: "DSC 16 bpc",
        qms_tfr_min: "QMS TFR minimum",
        qms_tfr_max: "QMS TFR maximum",
        m_delta: "M delta",
        scdc_present: "SCDC present",
        clear_reserved_bits: "Clear unused reserved speaker bits (20–23)",
        range_only: "Keep VRR feature flags when clearing the range",
        keep_dsc_fields: "Keep DSC format and transport fields when disabling DSC",
        cru_defaults: "Use compatibility defaults", cru_packing: "Compact trailing optional HDMI Forum fields",
        tv_byte: "TV resolution byte (0–255)", chunk_code: "DSC chunk code (1–63 or blank)",
        other_channels: "Channels (1–32)", other_extension: "Extension number (0–31)",
        other_flags: "Flags (0–255)", extension_flags: "Extension flags (0–7)",
        allow_assigned: "Use legacy byte encoding for this assigned extension",
        maximum_dm: "Room axis maxima (dm)", horizontal_total: "Horizontal total", vertical_total: "Vertical total",
        speaker_id: "Speaker ID", x_max: "X maximum", y_max: "Y maximum", z_max: "Z maximum",
        descriptor_size: "Descriptor size (bytes)", channels: "Maximum channels", native: "Native resolution",
        pixel_clock_khz: "Pixel clock (kHz)", vics: "Video codes", native_vics: "Native video codes",
        allow_unassigned: "Allow unassigned codes in offline draft",
        allow_repeats: "Allow repeated codes (offline draft)",
        add_missing_tv: "Add missing TV resolutions", speaker_layout: "Add speaker allocation",
        wide: "Use two-byte standard timing codes",
        address: "Physical address (A.B.C.D)", dmt_codes: "DMT resolutions", timing_type: "Timing type",
        clear_model_year: "Clear model year (leave unspecified)",
        clear_max_luminance: "Clear peak luminance",
        clear_max_frame_avg_luminance: "Clear frame-average peak luminance",
        clear_min_luminance: "Clear minimum luminance",
        clear_ictcp: "Also clear ICtCp flag in Colorimetry",
        target_min_nits: "Minimum luminance (cd/m²)",
        target_max_nits: "Maximum luminance (cd/m²)",
        target_min_pq: "Minimum PQ code (0–4095)",
        target_max_pq: "Maximum PQ code (0–4095)",
        global_dimming: "Global dimming supported",
        yuv422_12bit: "YCbCr 4:2:2 12-bit supported",
        copy_base_chromaticity: "Copy chromaticity from base block",
        clear_gamma: "Clear gamma (mark unspecified)",
        round_to_nearest: "Round luminance to nearest encodable value",
        dark_theme: "Prefer dark theme",
        clear_locations: "Clear all speaker locations",
        position: "List position (starting at 1)",
        index: "List position (starting at 1)",
        slot: "Descriptor slot (1–4)",
    };
    const labelOf = key => labels[key] || pretty(key);
    const dscToggleHelp = "Turning off DSC 1.2 clears its format flags, DSC FRL rate, slice count and chunk size. "
        + "QMS and the main link rate stay unchanged unless edited separately. "
        + "For checked export with DSC on, both FRL rates and the slice count must be nonzero. "
        + "To edit support independently, choose Keep DSC fields. Retaining fields with DSC off may require an offline draft.";
    const dscRateHelp = "With DSC on, both FRL rates must be nonzero. DSC FRL cannot exceed the main link rate. "
        + "Turn off DSC 1.2 before choosing No FRL.";
    const explain = {
        set_displayid_interface: "Use comma-separated color depths in bits per component. Removing every value clears that list. New custom color spaces or transfer curves need a separate definition. Keep them in an offline draft.",
        set_displayid_range: "DisplayID 2.x uses absolute dynamic limits of 0–255 Hz and 0–1023 Hz. Use positive rates for 1.x.",
        set_displayid_adaptive_sync: "Enter a base minimum of 0–255 Hz and a maximum of 1–1024 Hz. " +
            "For a new or changed range, the maximum must match the nominal rate of a listed CVT-RB3 timing. " +
            "Transition times use 0.25 ms steps. Records with unknown trailing bytes can be edited " +
            "but cannot take new rows.",
        set_displayid_compact_timing: "Enter the active area, blanking, front porch and sync width. Type II uses 8-pixel horizontal units and a 10 kHz clock step.",
        set_displayid_formula: "CVT and CVT-RB use multiples of 8 pixels. Type III derives its height from the selected aspect ratio.",
        set_infoframes: "List InfoFrames in priority order. Only vendor-specific entries use an OUI. Extra data is optional.",
        set_display_transfer: "Supply 8, 16 or 32 increasing sample values ending with 1023.",
        set_display_device: "Native width and height are the exact 16-bit values stored by the display. Set both bit depths and the aspect ratio when adding a record.",
        set_hdr10_plus: "These are encoded luminance indices. Use the values specified by the display manufacturer.",
        set_dolby_vision: "Edit Dolby Vision version flags and luminance targets. Full hex replacement is available under compatibility options.",
        set_standard_timings: "Choose a size or enter width and height. Width uses 8-pixel steps (256–2288) and refresh rate uses 60–123 Hz. Before EDID 1.3 code 0 means 1:1; EDID 1.3+ uses 16:10.",
        set_cvt_timings: "Enter an even number of active lines. Standard rates are 50, 60, 75 or 85 Hz. " +
            "Leave them blank for 60 Hz reduced blanking alone.",
        set_display_range_limits: "EDID 1.4 supports 1–510 Hz / kHz; earlier revisions support 1–255. Max pixel clock uses 10 MHz steps (0.25 MHz for CVT). Changing limits does not remove resolutions.",
        set_vrr_range: window.TOOLTIPS.vrr_max.description + " " + window.TOOLTIPS.vrr_max.impact
            + " Choose Keep VRR feature flags to clear only the two numbers.",
        add_hdmi_support: "Compatibility defaults set a 340 MHz TMDS clock (requires 8 bytes free). Otherwise the clock is unspecified (6 bytes).",
        add_hdmi_forum: "Requires 8 bytes free in this CTA extension. Compatibility defaults set a 600 MHz TMDS character rate and enable SCDC; otherwise both stay unset.",
        set_vrr_goal: "Set both rates to 0 to disable variable refresh. " + window.TOOLTIPS.vrr_min.impact,
        set_dsc_max_chunk_bytes: "In Size (KiB) mode, enter 1 to 64 KiB. Entering 0 resets an existing byte to code 0 " +
            "(1 KiB with DSC on) and leaves a missing byte absent.",
        set_dsc_1p2: dscToggleHelp,
        set_hdmi_forum_features: dscToggleHelp,
        set_hdmi_latency: "Select Unknown latency to clear a time, or No to mark it unsupported. " +
            "Leave the corresponding time blank in either case. A time of 0 ms means no delay.",
        set_max_frl_rate: dscRateHelp,
        set_dsc_frl_rate: dscRateHelp,
        set_dsc_max_slices: "Each code sets the slice count and clock limit. With DSC on, choose a nonzero slice count "
            + "for checked export. Unspecified means zero.",
        set_y420_capability_map: "Check the regular TV resolutions (1-based positions across all CTA sections) that support YCbCr 4:2:0, or enable All TV resolutions.",
        set_y420_video_modes: "Use decimal VICs 1–127 or 193–219. Mark native codes 1–64 in the separate list. " +
            "Codes 0, 128 and 220–255 require an offline draft.",
        set_hdmi_vics: "Choose up to seven HDMI resolutions. Codes 1–4 need matching CTA TV modes. " +
            "Numeric code overrides and repeats are available under compatibility options.",
        set_hdmi_tmds_clock: "Use 0–340 MHz in 5 MHz steps. For an offline draft, allow unassigned codes up to 1275 MHz.",
        set_max_tmds_character_rate: "Use 0 or 345–600 MHz in 5 MHz steps. For an offline draft, allow unassigned codes up to 1275 MHz.",
        set_video_preferences: "Order preferred video formats from highest to lowest priority.",
        set_native_video_resolution: "Select an existing video reference. Supply both physical dimensions to define a size.",
        set_video_formats: "Pick a resolution ID and its frame rates. Each row is encoded as a Video Format Descriptor.",
        add_audio_format: "For LPCM choose sample sizes. Compressed formats use bitrate, profile or format-specific flags.",
        set_hdmi_audio: "Leave the list empty for stream-only audio. Legacy HDMI 3D rows share one speaker layout: 9–12 channels for 10.2, 9–24 for 22.2, or 9–32 for 30.2.",
        set_hdr_static: "Peak and frame-average luminance accept 50–12,525.72 cd/m² (logarithmic encoding). Minimum luminance is positive up to 1% of the encoded peak. This metadata guides tone mapping and does not measure the panel.",
        set_cta_header: "All physical CTA sections share this header. The native count includes base detailed timings.",
        edit_record: "A record includes its header. Editing block bytes requires valid field lengths. Check every change before saving.",
        copy_resolutions: "Review the imported timing lists, ranges and extensions. Local product identity and HDMI address are retained.",
        set_cta_type8: "Enter decimal DMT IDs in order. For two-byte timing codes the editor looks up the corresponding VESA pair. Use the base slots or CTA video list first.",
        set_displayid_codes: "Choose a code family. Enter decimal IDs in order. DisplayID 1.x supports DMT and CTA bitmaps. DisplayID 2.x can store a DMT standard pair for each eligible ID.",
        set_display_color_management: "Use the display’s red, green and blue a3 and a2 coefficients. " +
            "Enter decimal values from −327.68 to 327.67. EDID stores each value in signed hundredths.",
        set_chromaticity: "Order: Red (x, y), Green (x, y), Blue (x, y), White (x, y). Use CIE 1931 values between 0 and 1 (quantized to 10-bit steps of 1/1024). Non-sRGB values clear sRGB default.",
        remove_display_descriptor: "The base block has four slots, numbered 1 to 4. Remove timings through the resolutions list.",
        set_displayid_tiled_topology: "Describe one tile in a larger display. Columns and rows start at 1 (upper-left is column 1, row 1).",
        set_cta_type10: "CVT-RB3 allows explicit blanking and early sync. CTA uses 460 µs for CVT-RB2.",
        set_displayid_parameters: "Use micrometres for display size. DisplayID 2.x uses color coordinates in steps of 1/4096 in order Red, Green, Blue, White (x, y). Enter all three native luminance values together or clear them together.",
        set_displayid_timing: "Enter full-frame counts. Detailed DisplayID timings use the clock precision of their section.",
        set_detailed_timing: "Stored EDID DTD bytes hold vertical counts per field for interlaced timings. The resolution calculator uses full frames.",
        set_speaker_allocation: "Select physical speaker positions. Standard presets use CTA-861-J / Linux-compatible masks; Annex V presets use separate surround/back bits (see compatibility options). "
            + "Use Room configuration for extended locations.",
        set_room_configuration: "One LPCM 3D format must cover both the speaker mask and the active location count. Leave the count blank without locations. Measure axis maxima from the listener in decimetres, with X to the right, Y forward and Z up.",
        set_speaker_locations: "Use one active speaker per channel. Coordinates are fractions of the room maxima in steps of 1/64. Unnamed speakers require coordinates.",
    };
    const unassignedVics = [0, 128, ...Array.from({length:36}, (_, i) => 220 + i)];
    const otherVideoModes = () => unassignedVics.map(code => ({
        code, name: code + " · Other · unassigned code · offline draft only",
    }));
    const videoSlot = op => op === "add_video_mode" || op === "set_video_mode";
    const legacyHdmi = op => op.startsWith("set_hdmi_") && op !== "set_hdmi_forum_features";
    const canBeNative = vic => vic >= 1 && vic <= 64;
    function videoParams(params) {
        if (params.vic != null && !canBeNative(params.vic)) params.native = false;
        if (unassignedVics.includes(params.vic)) params.allow_unassigned = true;
        return params;
    }

    const optionsFrom = (list, includeIndex = false) => list.map((v, i) => [i, includeIndex ? i + " · " + v : v]);
    function enumFor(name, op, catalog, doc, ext, fixed, schema) {
        const video = () => Object.entries(catalog.cta_modes).map(([vic, t]) => [
            vic, vic + " · " + t.width + " × " + t.height + (t.interlaced ? "i " : "p ") +
            t.refresh_hz + " Hz · " + t.aspect,
        ]);
        if (name === "product_type") {
            const list = ext?.decoded?.version_major === 2 ?
                ["Test equipment","Generic display","Television","Desktop productivity","Desktop gaming","Presentation","VR headset","AR headset"] :
                ["Test equipment","Display panel","Standalone display","Television receiver","Repeater or translator","Direct drive monitor"];
            return list.map((t,i)=>[i+1,(i+1)+" · "+t]);
        }
        if (name === "interface_code") return optionsFrom(["Analog","LVDS","TMDS","RSDS","DVI-D","DVI-I analog",
            "DVI-I digital","HDMI-A","HDMI-B","MDDI","DisplayPort","Proprietary digital"]);
        if (name === "min_vblank_us") {
            const times = Array.from({length:8}, (_,i) => 460 + 35*i);
            if (op === "set_displayid_formula") times.push(...Array.from({length:8}, (_,i) => 300 + 20*i));
            return times.map(us => [us, us + (us < 460 ? " µs · requires interface support" : " µs")]);
        }
        if (name === "h_blank" && (op === "set_cta_type10" || op === "set_displayid_formula"))
            return Array.from({length:16}, (_,i) => [80 + 8*i, (80 + 8*i) + " pixels"]);
        if (name === "aspect_code" && op==="set_displayid_formula")
            return optionsFrom(pictureAspects);
        if (name === "method" && op==="set_displayid_formula")
            return ["cvt","cvt-rb","cvt-rb2","cvt-rb3"].slice(0,({3:2,9:3,10:4})[fixed.timing_type]).map(v=>[v,v.toUpperCase()]);
        if (name === "kind" && op === "add_extension") return Object.entries(catalog.extensions);
        if (name === "family") return [["dmt","VESA DMT"],["cta","CTA VIC"],["hdmi","HDMI VIC"]];
        if (name === "max_bpc") return [6,8,10,12,14,16].map(n => [n,n+" bpc"]);
        if (name === "native_color_depth" && ext?.decoded?.version_major === 2)
            return [[0,"Unspecified"], ...[6,8,10,12,16].map(n => [n,n+" bpc"])];
        if (name === "method") return op === "set_cta_type10" ?
            ["cvt","cvt-rb","cvt-rb2","cvt-rb3"].map(x => [x, x.toUpperCase()]) : Object.entries(catalog.timing_methods);
        if (name === "digital_bit_depth") return optionsFrom(["Undefined","6 bpc","8 bpc","10 bpc","12 bpc","14 bpc","16 bpc","Reserved (7)"]);
        if (name === "analog_level") return optionsFrom(["0.700 / 0.300 V","0.714 / 0.286 V","1.000 / 0.400 V","0.700 / 0.000 V"]);
        if (name === "infoframe_type") return ["Vendor-specific","AVI","Source product description","Audio","MPEG","NTSC VBI","Dynamic range and mastering"].map((v,i)=>[i+1,v]);
        if (name === "channel" && op === "set_display_transfer") return optionsFrom(["White","Red","Green","Blue"]);
        if (name === "digital_interface") return optionsFrom(["Undefined","DVI","HDMI-A","HDMI-B","MDDI","DisplayPort"]);
        if (name === "color_type" && doc.base.features.video_input.is_digital && doc.base.edid_revision === 4)
            return optionsFrom(["RGB","RGB and 4:4:4","RGB and 4:2:2","RGB, 4:4:4 and 4:2:2"]);
        if (name === "color_type") return optionsFrom(["Monochrome","RGB","Other color","Undefined"]);
        if (name === "slices") return catalog.dsc_slices.map(([s, mhz], i) =>
            [i, i ? s + " slices at " + mhz + " MHz · code " + i : "Unspecified"]);
        if (name === "new_frl_rate" || (name === "rate" && op === "set_dsc_frl_rate"))
            return catalog.frl_gbps.map((v, i) => [i, i ? v + " Gbit/s · FRL " + i : "No FRL"]);
        if (name === "format_code") return (schema.choices || Object.keys(catalog.formats)).map(k => [k,k+" · "+catalog.formats[k]]);
        if (op === "set_hdmi_audio" && name === "max_streams")
            return [[1,"Single stream"],[2,"2 streams"],[3,"3 streams"],[4,"4 streams"]];
        if (name === "speaker_layout")
            return Object.keys(catalog.speaker_layouts).filter(key => key !== "stereo")
                .map(key => [key, key.replace("legacy-", "Legacy ")]);
        if (op === "set_hdmi_audio" && name === "layout")
            return [[1,"10.2 channels"],[2,"22.2 channels"],[3,"30.2 channels"]];
        if (op === "set_speaker_locations" && name === "speaker_id")
            return Object.entries(catalog.speaker_ids).map(([id, label]) => [id, id+" · "+label]);
        if (name === "format_code_extension") return Object.entries(catalog.audio_extensions).map(([k,v]) => [k,k+" · "+v]);
        if (name === "vic") {
            const modes = video();
            if (videoSlot(op)) modes.push(...otherVideoModes().map(item => [item.code, item.name]));
            return modes;
        }
        if (name === "timing_support") return [[0,"Default GTF"],[1,"Range limits only"],[2,"Secondary GTF"],[4,"CVT"]];
        if (name === "sync_type") return optionsFrom(["Analog composite","Bipolar analog","Digital composite","Digital separate"]);
        if (name.endsWith("_overunderscan")) return optionsFrom([
            name === "pt_overunderscan" ? "Use CE or IT scan behavior" : "Not supported",
            "Always overscan", "Always underscan", "Both supported",
        ]);
        if (name === "target" || name === "destination_target") return [["base","Base"],["cta","CTA"],["vtb","VTB"]];
        if (name === "timing_type") return [[1,"Type I"],[7,"Type VII"]];
        if (name === "preferred_rate") return [50,60,75,85].map(hz => [hz, hz+" Hz"]);
        if (name === "aspect_ratio" && op.includes("timings")) {
            if (op === "set_cvt_timings") {
                const aspects = ["4:3","16:9","16:10"];
                if (fixed?.target !== "vtb") aspects.push("15:9");
                return aspects.map(v => [v,v]);
            }
            const values = [doc.base.edid_revision < 3 ? "1:1" : "16:10","4:3","5:4","16:9"];
            return values.map(v => [v,v]);
        }
        if (name === "rid") return catalog.video_formats.map(t =>
            [t.rid, t.rid + " · " + t.width + " × " + t.height + " · " + t.aspect]);
        return null;
    }

    const numberLists = {
        sample_rates_khz: "32, 44.1, 48", rates: "60, 120", bit_depths: "16, 20, 24",
        vics: "16, 31, 97", native_vics: "16", codes: "1, 2, 3", references: "16, 129",
        luminance_codes: "128, 96, 12", svd_indices: "1, 2, 3",
    };
    function simpleList(input, name, type, label) {
        const raw = input.value.trim();
        if (!raw) return [];
        return raw.split(",").map(piece => {
            const item = piece.trim();
            if (!item || !/^-?(?:\d+(?:\.\d*)?|\.\d+)$/.test(item) ||
                (type === "int" && !/^-?\d+$/.test(item)) ||
                (type === "int" ? !Number.isSafeInteger(Number(item)) : !Number.isFinite(Number(item)))) {
                invalid(input, label + " needs comma-separated " + (type === "int" ? "whole numbers." : "numbers."));
            }
            return Number(item);
        });
    }
    function checkGroup(label, values, selected, {tooltipKey = null, itemTooltip = null} = {}) {
        const group = node("fieldset", {class: "ew-checks", role: "group"}, node("legend", {}, label));
        if (tooltipKey) attachTooltip(group, tooltipKey);
        const controls = values.map(([value, text]) => {
            const input = node("input", {type: "checkbox", checked: selected.includes(value)});
            const itemTip = itemTooltip ? itemTooltip(value) : tooltipKey;
            if (itemTip) attachTooltip(input, itemTip);
            group.append(node("label", {}, input, text));
            return {input, value};
        });
        return {el: group, controls, read: () => controls.filter(c => c.input.checked).map(c => c.value)};
    }
    // CRU 1.5.3 StandardResolutionClass. The EDID revision determines which
    // ratios can actually be encoded. Only width, aspect and Hz go on the wire.
    const standardPresets = [
        [640,"4:3"], [720,"5:4"], [800,"4:3"], [1024,"4:3"], [1152,"4:3"],
        [1280,"16:9"], [1280,"16:10"], [1280,"4:3"], [1280,"5:4"], [1440,"16:10"],
        [1600,"16:9"], [1600,"4:3"], [1680,"16:10"], [1792,"4:3"], [1800,"5:4"],
        [1856,"4:3"], [1920,"16:9"], [1920,"16:10"], [1920,"4:3"], [2048,"4:3"],
    ];
    function standardSize(mode, width, height, aspect, rate, allowEmpty = false) {
        const lines = (w, ratio) => {
            const [a,b] = ratio.split(":").map(Number);
            return Math.floor(w*b/a);
        };
        let ratios, original, custom, typed;
        const sync = () => {
            const w = Number(width.value);
            if (typed) {
                const h = /^\d+$/.test(height.value.trim()) ? Number(height.value) : NaN;
                aspect.value = ratios.find(r => w > 0 && lines(w,r) === h) || "";
            } else {
                height.value = w > 0 && aspect.value ? String(lines(w,aspect.value)) : "";
            }
            const ok = aspect.value && (height.value || (allowEmpty && !width.value));
            height.setCustomValidity(ok ? "" : "Height must match the width at " + ratios.join(", ") + ".");
            if (ok) height.removeAttribute("aria-invalid");
            const key = w + "/" + aspect.value;
            mode.value = (allowEmpty && !width.value && !height.value && !rate.value) ? "" :
                Array.from(mode.options).some(o => o.value === key) ? key : "other";
            if (mode.value === "other" && (width.value || height.value))
                custom = [width.value,height.value,aspect.value,typed];
        };
        width.addEventListener("input", () => {
            if (!width.value) {
                typed = false;
                if (!aspect.value) aspect.value = original;
            }
            sync();
        });
        aspect.addEventListener("input", () => { typed = false; sync(); });
        height.addEventListener("input", () => { typed = true; sync(); });
        mode.addEventListener("input", () => {
            typed = false;
            if (!mode.value) {
                width.value = rate.value = height.value = "";
                aspect.value = original;
            } else if (mode.value === "other") {
                [width.value,height.value,aspect.value,typed] = custom || ["","",ratios[0],false];
                if (!rate.value) rate.value = "60";
            } else {
                [width.value,aspect.value] = mode.value.split("/");
                if (!rate.value) rate.value = "60";
            }
            sync();
        });
        return () => {
            ratios = Array.from(aspect.options, o => o.value).filter(Boolean);
            original = aspect.value;
            custom = null;
            typed = false;
            mode.disabled = height.disabled = false;
            mode.replaceChildren();
            if (allowEmpty) mode.append(option("", "Unused"));
            for (const [w,r] of standardPresets) {
                if (ratios.includes(r)) mode.append(option(w+"/"+r, w+" × "+lines(w,r)+" ("+r+")"));
            }
            mode.append(option("other","Other"));
            sync();
        };
    }

    function standardSlots(base, target) {
        if (target === "base") return 8;
        const preferred = base.edid_revision >= 3 || (parseInt(base.raw.slice(48,50),16) & 2);
        const records = base.edid_revision < 2 ? 0 : base.descriptors.filter((d,i) =>
            d.tag === 0xfa || ((i || !preferred) && /^000000(?:00|10)0{28}$/.test(d.raw))).length;
        return (target === "combined" ? 8 : 0) + 6*records;
    }

    function hdmiAudioRow(fields, row) {
        const [format, , , flags] = fields;
        const sizes = [[1, "16 bits"], [2, "20 bits"], [4, "24 bits"]];
        const selected = row?.[0] === 1 ? sizes.filter(([bit]) => bit & row[3]).map(([bit]) => bit) : [];
        const depths = checkGroup("LPCM sample sizes", sizes, selected);
        flags.el.before(depths.el);
        if (row?.[0] !== 9) flags.control.value = "";
        const update = () => {
            depths.el.hidden = format.control.value !== "1";
            flags.el.hidden = format.control.value !== "9";
        };
        format.control.addEventListener("change", update);
        update();
        const readFlags = flags.read;
        flags.read = () => depths.el.hidden ? readFlags() : depths.read().reduce((mask, bit) => mask | bit, 0);
    }
    function generator(name, schema, ctx, initial) {
        const {catalog, operation, doc} = ctx;
        const cvtRates = operation === "set_cvt_timings" && name === "rates";
        const label = cvtRates ? "Standard rates (Hz)" :
            name === "cru_packing" && legacyHdmi(operation) ? "Pack optional HDMI fields for CRU" :
            operation === "set_cvt_timings" && name === "reduced_blanking" ? "60 Hz reduced blanking" :
            operation === "set_cta_type10" && name === "video_optimized" ? labels.alternate_rate :
            operation === "set_colorimetry" && name === "allow_unassigned" ?
                "Allow reserved metadata bits in offline draft" : labelOf(name);
        const required = Boolean(schema.required);
        const seeded = initial !== null && initial !== undefined;
        const kind = schema.type;
        if (operation === "set_hdmi_audio" && name === "sample_rates_khz")
            return checkGroup(label, catalog.sample_rates.map(rate => [rate, rate+" kHz"]), initial || []);
        if (name === "timings" && operation === "set_established_timings") {
            const modes = ctx.fixed?.cru_mask ? catalog.cru_established : catalog.established;
            return checkGroup(label, modes.map(t => [t, t.replace("@", " · ") + " Hz"]), initial || []);
        }
        if (name === "dmt_codes") {
            return checkGroup(label, catalog.established_iii.map(code => {
                const m = catalog.dmt_modes[code];
                const text = m.width + " × " + m.height + " · " + m.refresh_hz + " Hz" + (m.reduced_blanking ? " RB" : "");
                return [code, text];
            }), initial || []);
        }
        if (kind === "tuple") {
            const names = name === "polarity" ? ["h_sync_positive","v_sync_positive"] :
                (name === "maximum_dm" ? ["x_max","y_max","z_max"] : ["x","y","z"]);
            const fields = schema.items.map((item,i) => generator(names[i], {...item, required: false}, ctx, initial?.[i]));
            const el = node("fieldset", {class:"ew-triplet", oninput:clearGroupError},
                node("legend", {}, label), ...fields.map(x => x.el));
            return {el, read: () => {
                const list = fields.map(f => f.read());
                if (list.every(v => v === undefined)) return schema.nullable ? null : undefined;
                const missing = list.indexOf(undefined);
                if (missing !== -1) invalid(fields[missing].control, "Complete every value for " + label + ".");
                return list;
            }};
        }
        if (kind === "list" && (schema.item.type === "tuple" || schema.item.type === "object")) {
            const group = node("fieldset", {class: "ew-list"}, node("legend", {}, label));
            const wrap = node("div", {class: "ew-list-rows"});
            const fields = new Map();
            const rowBytes = ctx.ext?.tag === 16 && name === "timings" &&
                ({set_standard_timings:2, set_cvt_timings:3})[operation];
            const standard = operation === "set_standard_timings" && name === "timings";
            const slots = standard && !rowBytes ? standardSlots(doc.base, ctx.fixed?.target ?? "base") : null;
            const capacity = rowBytes || standard ? node("p", {class:"ew-hint", role:"status"}) : null;
            let changed = false;
            function add(row) {
                if (standard && row == null) row = [640,"4:3",60];
                const keys = schema.keys;
                const keyTypes = schema.item.type === "tuple" ? schema.item.items :
                    keys.map(key => schema.item.fields[key]);
                const readouts = keys.map((key,i) => {
                    const item = Array.isArray(row) ? row[i] : row?.[key];
                    const value = key === "preferred_rate" ? row?.unsupported_preference ?? item : item;
                    return generator(key, {...keyTypes[i], required:true}, ctx, value);
                });
                const line = node("div", {class:"ew-data-row"}, ...readouts.map(f => f.el));
                if (row?.unsupported_preference != null) {
                    line.append(node("p", {class:"ew-hint"}, "Original preference " + row.unsupported_preference +
                        " Hz is unsupported. This timing falls back to " + row.preferred_rate +
                        " Hz. Choose a supported preference if you change this row."));
                }
                if (standard) {
                    const [width, aspect, rate] = readouts;
                    const mode = node("select", {"data-field":"standard_mode"});
                    const height = node("input", {type:"text", inputMode:"numeric", "data-field":"standard_height"});
                    const picker = labelled("Resolution size",mode);
                    picker.classList.add("ew-wide");
                    line.prepend(picker);
                    width.el.after(labelled("Height (lines)",height));
                    const reset = standardSize(mode,width.control,height,aspect.control,rate.control);
                    reset();
                    const readAspect = aspect.read;
                    aspect.read = () => {
                        if (!height.validity.valid) invalid(height, friendlyValidationMessage(height, "Height (lines)"));
                        return readAspect();
                    };
                }
                if (operation === "set_hdmi_audio") hdmiAudioRow(readouts, row);
                const move = forward => {
                    const other = forward ? line.nextElementSibling : line.previousElementSibling;
                    if (!other) return;
                    if (forward) other.after(line); else other.before(line);
                    changed = true;
                    line.dispatchEvent(new Event("change", {bubbles:true}));
                    update();
                };
                const actions = node("div", {class:"ew-inline"},
                    button("↑", () => move(false)), button("↓", () => move(true)),
                    button("Remove", () => {
                        line.remove(); fields.delete(line); changed = true; update();
                        wrap.dispatchEvent(new Event("change", {bubbles:true}));
                    }));
                line.append(actions);
                fields.set(line, () => {
                    const values = readouts.map(c => c.read());
                    return schema.item.type === "tuple" ? values : Object.fromEntries(keys.map((k,i) => [k,values[i]]));
                });
                wrap.append(line);
            }
            function update() {
                if (slots !== null) {
                    const left = Math.max(0, slots - wrap.childElementCount);
                    more.disabled = !left;
                    capacity.textContent = left + (left === 1 ? " row" : " rows") + " available";
                } else if (rowBytes) {
                    // The other two VTB lists keep their space while this one changes.
                    const free = ctx.ext.free + ((initial?.length ?? 0) - wrap.childElementCount) * rowBytes;
                    const slots = Math.floor(free / rowBytes);
                    more.disabled = slots <= 0;
                    capacity.textContent = free + (free === 1 ? " byte" : " bytes") + " free · " +
                        slots + (slots === 1 ? " row" : " rows") + " available";
                }
                Array.from(wrap.children).forEach((row,i) => {
                    const buttons = row.querySelectorAll(".ew-inline button");
                    buttons[0].disabled = i === 0;
                    buttons[1].disabled = i === wrap.children.length - 1;
                    buttons[0].setAttribute("aria-label", "Move row " + (i+1) + " up");
                    buttons[1].setAttribute("aria-label", "Move row " + (i+1) + " down");
                    buttons[2].setAttribute("aria-label", "Remove row " + (i+1));
                });
            }
            for (const row of initial || []) add(row);
            const more = button("+ Add row", () => {
                add(null); changed = true; update();
                wrap.lastElementChild.querySelector("input,select").focus();
                wrap.dispatchEvent(new Event("change", {bubbles:true}));
            });
            group.append(wrap, more);
            if (capacity) group.append(capacity);
            update();
            return {el:group, read: () => !required && !changed && !wrap.children.length ?
                undefined : Array.from(wrap.children, r => fields.get(r)())};
        }
        if (name === "product_code" || name === "model_code") {
            return productCodeField(initial, {
                label, tooltipKey: tooltipKeyFor(name, operation), required, fieldName: name,
            });
        }
        let control;
        const reserved = operation === "set_colorimetry" && /^md[123]$/.test(name);
        const items = reserved ?
            (ctx.current?.[name] ? [[false, "Clear reserved bit"]] : [[true, "Set reserved bit"]]) :
            enumFor(name, operation, catalog, doc, ctx.ext, ctx.fixed, schema) ||
            (kind === "enum" && schema.choices.every(value => typeof value === "string")
                ? schema.choices.map(value => [value, value]) : null);
        const empty = required ? "Choose…" : "Leave unchanged";
        if (kind === "bool" || items) {
            const values = items || [[true, "Yes"], [false, "No"]];
            if (operation === "set_speaker_locations" && name === "speaker_id" && seeded &&
                !Object.hasOwn(catalog.speaker_ids, initial)) {
                values.push([initial, initial + " · Reserved (keep this row unchanged)"]);
            }
            control = choices([["", empty], ...values], seeded ? initial : "");
            if (name === "digital_bit_depth") {
                const reserved = control.querySelector('option[value="7"]');
                if (reserved) reserved.disabled = true;
            }
        } else if (["set_localized_strings","add_localized_table"].includes(operation) &&
                   ["manufacturer","model","serial"].includes(name)) {
            control = node("textarea", {rows:2, spellcheck:false, value:initial ?? "", dir:"auto"});
        } else if (kind === "hex") {
            control = node("textarea", {rows:2, spellcheck:false, placeholder:"Hexadecimal bytes", value:initial ?? ""});
        } else {
            const isOneBasedSlot = (name === "position" || name === "index" || name === "slot") &&
                ["add_video_mode","add_audio_format","add_displayid_timing","program_timing","remove_display_descriptor"].includes(operation);
            const displayInit = isOneBasedSlot && seeded && Number.isInteger(initial) ? initial + 1 : initial;
            const mode = kind === "float" ? "decimal" : kind === "int" ? "numeric" : "text";
            control = node("input", {
                type:"text", inputMode:mode, autocomplete:"off", spellcheck:false,
                placeholder: cvtRates ? "50, 60, 75, 85" :
                    isOneBasedSlot ? (required ? "1–4" : "Append") :
                    numberLists[name] || (required ? "" : "Leave unchanged"),
                value: Array.isArray(displayInit) ? displayInit.join(", ") : displayInit ?? "",
            });
        }
        if (kind === "int" && schema.nullable && required) control.placeholder =
            name === "channels" ? "Blank for formats without channels" : "Optional";
        control.dataset.field = name;
        const el = labelled(label + (required && !schema.nullable && !cvtRates ? " *" : ""), control, tooltipKeyFor(name, operation));
        if (kind === "hex" || kind === "list") el.classList.add("ew-wide");
        if (kind === "list") el.append(node("small", {}, "Separate values with commas."));
        const originalInput = control.value;
        const read = () => {
            const str = control.value;
            if (operation === "set_localized_strings") return str === originalInput ? undefined : str;
            if (str && (operation === "set_monitor_name" && name === "name" ||
                        operation === "set_monitor_serial" && name === "serial" ||
                        operation === "set_display_text" && name === "text")) {
                return validateAscii(control, label, 1, 13);
            }
            if (!str.trim() && kind !== "list") {
                if (required && schema.nullable) return null;
                if (required && kind === "hex" && name === "flags_hex") return "";
                if (required) invalid(control, label + " is required.");
                return undefined;
            }
            if (name === "address" && operation.startsWith("add_hdmi_")) return parsePhysicalAddress(control, required);
            if (name === "address" && operation === "set_hdmi_physical_address") return parsePhysicalAddress(control, required);
            if (name === "model_string" && operation === "set_displayid_product_identity") {
                const isV2 = ctx.ext?.decoded?.version_major === 2;
                return validateAscii(control, label, 0, null, {requireAscii: isV2, maxUtf8Bytes: 106});
            }
            if (operation === "set_displayid_product_identity" && name === "manufacturer") {
                const isV2 = ctx.ext?.decoded?.version_major === 2;
                const val = str.trim();
                if (isV2 && !/^(?:[0-9a-f]{2}-){2}[0-9a-f]{2}$/i.test(val)) {
                    invalid(control, "DisplayID 2.x manufacturer must be a 3-byte OUI formatted as AA-BB-CC.");
                }
                if (!isV2 && !/^[A-Z]{3}$/.test(val)) {
                    invalid(control, "DisplayID 1.x manufacturer must be 3 uppercase letters (A–Z).");
                }
                return isV2 ? val.toUpperCase() : val;
            }
            if (operation === "set_displayid_product_identity" && name === "week") {
                const n = numeric(control, true, label);
                const maxWeek = ctx.ext?.decoded?.version_major === 2 ? 52 : 54;
                if (n !== 255 && (n < 0 || n > maxWeek)) {
                    invalid(control, label + " must be 0–" + maxWeek + " (or 255 for a model-year flag).");
                }
                return n;
            }
            if (operation === "set_displayid_product_identity" && name === "model_year") {
                const n = numeric(control, true, label);
                const minYear = ctx.ext?.decoded?.version_major === 2 ? 2015 : 2000;
                if (n < minYear || n > 2255) invalid(control, label + " must be " + minYear + "–2255.");
                return n;
            }
            if (operation === "set_displayid_range" && name === "min_hz") {
                const n = numeric(control, true, label);
                const lo = ctx.ext?.decoded?.version_major === 2 ? 0 : 1;
                if (n < lo || n > 255) invalid(control, label + " must be " + lo + "–255 Hz.");
                return n;
            }
            if (operation === "set_displayid_range" && name === "max_hz") {
                const n = numeric(control, true, label);
                const v2 = ctx.ext?.decoded?.version_major === 2;
                const lo = v2 ? 0 : 1, hi = v2 ? 1023 : 255;
                if (n < lo || n > hi) invalid(control, label + " must be " + lo + "–" + hi + " Hz.");
                return n;
            }
            if (operation === "set_displayid_adaptive_sync" && name === "min_hz") {
                const n = numeric(control, true, label);
                if (n < 0 || n > 255) invalid(control, label + " must be 0–255 Hz.");
                return n;
            }
            if (operation === "set_displayid_adaptive_sync" && name === "max_hz") {
                const n = numeric(control, true, label);
                if (n < 1 || n > 1024) invalid(control, label + " must be 1–1024 Hz.");
                return n;
            }
            if (operation === "set_displayid_adaptive_sync" && (name === "increase_ms" || name === "decrease_ms")) {
                const n = numeric(control, false, label);
                if (n < 0 || n > 63.75 || Math.abs(Math.round(n * 4) - n * 4) > 1e-6) {
                    invalid(control, label + " must be 0–63.75 ms in steps of 0.25 ms.");
                }
                return n;
            }
            if (operation === "set_vrr_range" && name === "min_hz") {
                const n = numeric(control, true, label);
                if (n < 0 || n > 48) invalid(control, label + " must be 0 (off) or 1–48 Hz.");
                return n;
            }
            if (operation === "set_vrr_range" && name === "max_hz") {
                const n = numeric(control, true, label);
                if (n < 0 || n > 1023 || (n > 0 && n < 100)) {
                    invalid(control, label + " must be 0 (follows active mode) or 100–1023 Hz.");
                }
                return n;
            }
            if (operation === "set_max_tmds_character_rate" && name === "rate_mhz") {
                const allowDraft = ctx.current?.allow_unassigned === true ||
                    control.closest(".ew-fields")?.querySelector('[data-field="allow_unassigned"]')?.value === "true";
                return validateForumTmds(numeric(control, true, label), control, allowDraft);
            }
            if (operation === "set_hdmi_tmds_clock" && name === "clock_mhz") {
                const allowDraft = ctx.current?.allow_unassigned === true ||
                    control.closest(".ew-fields")?.querySelector('[data-field="allow_unassigned"]')?.value === "true";
                return validateLegacyTmds(numeric(control, true, label), control, allowDraft);
            }
            if (operation === "set_dsc_max_chunk_bytes" && name === "chunk_kb") {
                const n = numeric(control, true, label);
                if (n < 0 || n > 64) invalid(control, label + " must be 0 (reset existing code) or 1–64 KiB.");
                return n;
            }
            if ((name === "position" || name === "index" || name === "slot") &&
                ["add_video_mode","add_audio_format","add_displayid_timing","program_timing","remove_display_descriptor"].includes(operation)) {
                const n = numeric(control, true, label);
                const max = name === "slot" ? 4 : Infinity;
                if (n < 1 || n > max) invalid(control, name === "slot" ? "Choose a descriptor slot from 1 to 4." : label + " must be 1 or greater.");
                return n - 1;
            }
            if (kind === "bool") return str === "true";
            if (kind === "enum" && schema.choices.every(Number.isInteger)) return numeric(control,true,label);
            if (kind === "int" || kind === "float") return numeric(control,kind === "int",label);
            if (kind === "hex") {
                const raw = str.replace(/\s+/g,"");
                if (!/^(?:[\da-f]{2})+$/i.test(raw)) invalid(control, label + " needs pairs of hexadecimal digits (0–9, A–F).");
                return raw;
            }
            if (kind === "list") {
                if (!required && !str.trim() && !seeded) return undefined;
                return simpleList(control, name, schema.item.type, label);
            }
            return str;
        };
        return {el, read, control};
    }

    // Only the selected representation contributes to the operation. Codes are
    // translated into ordinary video and chunk edits so validation stays shared.
    function videoByteFields(ctx, parts, current) {
        const mode = choices([["vic","VIC and Native"],["byte","Numeric SVD byte (legacy)"]], "vic");
        const original = current.vic == null ? "" : current.vic + (current.native ? 128 : 0);
        const raw = generator("tv_byte", {type:"int",required:true}, ctx, original);
        const notice = hint("Choose a defined VIC before normal export or device use.");
        const nativeReason = hint("Native flag is only defined for VIC 1–64 (CTA-861).");
        const select = parts.vic.control;
        const allOptions = Array.from(select.options).map(o => ({value: o.value, text: o.text}));
        const searchInput = node("input", {
            type: "search", autocomplete: "off", spellcheck: false,
            placeholder: "Filter (e.g. 4K, 1080p, 1440p, 720p, HDR, VIC 97)",
        });
        searchInput.dataset.field = "vic_search";
        const searchField = labelled("Filter video formats", searchInput, "video_mode_search");
        searchField.classList.add("ew-wide");
        const status = node("small", {class: "ew-hint", "aria-live": "polite"});
        searchField.append(status);
        const nativeByte = value => value >= 129 && value <= 192;
        mode.dataset.field = "tv_input";
        const compat = cruDetails("Compatibility / numeric byte input", labelled("TV resolution input", mode), raw.el);
        parts.vic.el.before(searchField);
        parts.native.el.after(nativeReason, notice, compat);
        const applySearch = () => {
            const q = searchInput.value;
            const keep = select.value;
            const blank = allOptions.filter(o => o.value === "");
            const real = allOptions.filter(o => o.value !== "");
            const matches = filterVideoModes(real.map(o => ({code: o.value, name: o.text})), q);
            select.replaceChildren(...blank.map(o => option(o.value, o.text)), ...matches.map(m => option(m.code, m.name)));
            if (matches.length === 1 && q.trim()) {
                select.value = String(matches[0].code);
                status.textContent = "1 match selected: " + matches[0].name;
            } else if (matches.some(m => String(m.code) === keep)) {
                select.value = keep;
                status.textContent = q.trim() ? matches.length + " matching formats" : "";
            } else {
                select.value = "";
                status.textContent = q.trim() ? (matches.length ? matches.length + " matching formats" : "No matching formats. Try 4K, 1080p, 1440p, 720p, or a VIC number.") : "";
            }
            update();
        };
        const update = () => {
            const byByte = mode.value === "byte";
            raw.el.hidden = !byByte;
            parts.vic.el.hidden = byByte;
            searchField.hidden = byByte;
            const vic = byByte ? (raw.control.value.trim() ? Number(raw.control.value) : null) :
                select.value === "" ? current.vic : Number(select.value);
            const cantNative = vic != null && !canBeNative(vic);
            parts.native.control.disabled = byByte || cantNative;
            if (!byByte && cantNative) parts.native.control.value = "false";
            parts.native.el.hidden = byByte;
            nativeReason.hidden = byByte || !cantNative;
            notice.hidden = !unassignedVics.includes(vic);
        };
        searchInput.addEventListener("input", applySearch);
        mode.addEventListener("change", () => { if (mode.value === "byte") compat.open = true; update(); });
        raw.control.addEventListener("input", update);
        select.addEventListener("change", update);
        update();
        return () => {
            if (mode.value !== "byte") return {};
            compat.open = true;
            const value = raw.read();
            if (value < 0 || value > 255) invalid(raw.control, "Enter a TV byte from 0 to 255.");
            const native = nativeByte(value);
            return {vic:native ? value - 128 : value, native};
        };
    }

    function chunkCodeFields(ctx, parts, current) {
        const mode = choices([["kib","Size (KiB)"],["code","Chunk code (1–63)"]], "kib");
        const raw = generator("chunk_code", {type:"int"}, ctx, current.chunk_kb > 1 ? current.chunk_kb - 1 : "");
        raw.el.append(node("small", {}, "Code 1 means 2 KiB. Blank writes zero for a populated DSC group " +
            "(1 KiB with DSC on). Trailing empty groups are compacted."));
        mode.dataset.field = "chunk_input";
        const compat = cruDetails("Compatibility / chunk code input", labelled("DSC chunk input", mode), raw.el);
        parts.chunk_kb.el.after(compat);
        parts.chunk_kb.el.append(node("small", {}, "Enter 1–64 KiB, or 0 to reset an existing chunk byte (leaves a missing byte absent)."));
        const update = () => {
            const byCode = mode.value === "code";
            raw.el.hidden = !byCode;
            parts.chunk_kb.el.hidden = byCode;
        };
        mode.addEventListener("change", () => { if (mode.value === "code") compat.open = true; update(); });
        update();
        return () => {
            if (mode.value !== "code") return {};
            compat.open = true;
            const value = raw.read();
            if (value == null) return {chunk_kb:0,cru_packing:true};
            if (value < 1 || value > 63) invalid(raw.control, "Enter a DSC chunk code from 1 to 63 or leave it blank.");
            return {chunk_kb:value + 1,cru_packing:true};
        };
    }

    function hdmiVicRows(catalog, field, repeats) {
        // The existing decimal field owns the list and the reviewed operation.
        const input = field.control;
        input.placeholder = "1, 2, 3";
        const group = node("fieldset", {class:"ew-list", role:"group"});
        const rawDetails = cruDetails("Edit numeric code list / offline draft");
        field.el.before(group, rawDetails);
        rawDetails.append(field.el);
        const picker = choices(Object.entries(catalog.hdmi_vics).map(([code, vic]) => {
            const mode = catalog.cta_modes[vic];
            const size = mode.width + " × " + mode.height + (mode.interlaced ? "i " : "p ");
            return [code, "HDMI " + code + " · " + size + mode.refresh_hz + " Hz · CTA " + vic];
        }));
        const other = node("optgroup", {label:"Other codes · offline draft only"});
        for (let code = 0; code <= 255; code++) {
            if (!Object.hasOwn(catalog.hdmi_vics, code)) other.append(option(code, code + " · Offline draft only"));
        }
        picker.append(other);

        function update(values, focus) {
            input.value = values.join(", ");
            input.dispatchEvent(new Event("input", {bubbles:true}));
            group.querySelectorAll("select")[focus]?.focus();
        }
        function render() {
            const tokens = input.value.trim() ? input.value.split(",").map(s => s.trim()) : [];
            if (tokens.length > 7 || tokens.some(s => !/^\d+$/.test(s) || Number(s) > 255)) {
                rawDetails.open = true;
                group.replaceChildren(hint("Finish the numeric list below using up to seven codes from 0 to 255."));
                return;
            }
            const values = tokens.map(Number);
            group.replaceChildren(node("legend", {}, "HDMI resolutions · " + values.length + " of 7"));
            function menu(index) {
                const add = index === values.length;
                const select = picker.cloneNode(true);
                if (add) select.prepend(option("", "+ Add HDMI resolution…"));
                select.setAttribute("aria-label", add ? "Add HDMI resolution" : "HDMI resolution " + (index + 1));
                select.value = add ? "" : String(values[index]);
                for (const code of values) {
                    if (repeats.value !== "true" && code !== values[index])
                        select.querySelector('option[value="' + code + '"]').disabled = true;
                }
                select.addEventListener("change", () => {
                    if (select.value === "") return;
                    values[index] = Number(select.value);
                    update(values, index);
                });
                return select;
            }
            values.forEach((code, i) => {
                const move = to => {
                    values[i] = values[to];
                    values[to] = code;
                    update(values, to);
                };
                const up = button("↑", () => move(i - 1), "ew-button ew-arrow");
                const down = button("↓", () => move(i + 1), "ew-button ew-arrow");
                const remove = button("Remove", () => {
                    values.splice(i, 1);
                    update(values, i);
                });
                up.disabled = i === 0;
                down.disabled = i === values.length - 1;
                const label = "HDMI resolution " + (i + 1);
                up.setAttribute("aria-label", "Move " + label + " up");
                down.setAttribute("aria-label", "Move " + label + " down");
                remove.setAttribute("aria-label", "Remove " + label);
                const actions = node("div", {class:"ew-inline"}, up, down, remove);
                group.append(node("div", {class:"ew-row"}, menu(i), actions));
            });
            const add = menu(values.length);
            add.disabled = values.length === 7;
            group.append(add);
        }
        input.addEventListener("input", render);
        repeats.addEventListener("change", render);
        render();
    }

    function timingCodes(ctx, parts) {
        const {catalog, fixed} = ctx;
        const codes = parts.codes.control;
        const picker = choices([], "");
        const field = labelled("Append DMT resolution", picker);
        const getFamily = () => parts.family?.control.value || fixed.family || "dmt";
        const refresh = () => {
            const dmt = getFamily() === "dmt";
            const bitmap = parts.bitmap?.control.value === "true" || fixed.bitmap;
            const wide = parts.wide;
            field.hidden = !dmt;
            if (wide) wide.el.hidden = !dmt || Boolean(bitmap);
            if (!dmt) return;
            const usePair = wide && !wide.el.hidden &&
                (wide.control.value ? wide.control.value === "true" : ctx.current?.wide);
            const used = new Set(codes.value.split(",").map(value => Number(value.trim())));
            picker.replaceChildren(option("", "Choose a resolution…"));
            for (const [id,t] of Object.entries(catalog.dmt_modes)) {
                const pair = catalog.dmt_standard_codes[id];
                if ((usePair && !pair) || (bitmap && Number(id)>80)) continue;
                const label = [id,t.width+" × "+t.height+(t.interlaced?"i":"p"),t.refresh_hz+" Hz",
                    t.reduced_blanking?"RB":"",usePair?pair.toUpperCase().match(/../g).join(" "):""];
                const item = option(id, label.filter(Boolean).join(" · "));
                item.disabled = used.has(Number(id));
                picker.append(item);
            }
        };
        picker.addEventListener("change", () => {
            if (!picker.value) return;
            codes.value = [codes.value.trim(),picker.value].filter(Boolean).join(", ");
            codes.dispatchEvent(new Event("input", {bubbles:true}));
        });
        parts.codes.el.before(field);
        codes.addEventListener("input",refresh);
        for (const part of [parts.family,parts.wide,parts.bitmap]) part?.control.addEventListener("change",refresh);
        refresh();
    }

    function speakerPresets(ctx, parts) {
        const controls = node("div", {class:"ew-inline ew-wide"});
        const legacyControls = node("div", {class:"ew-inline"});
        const change = positions => {
            for (const [name, part] of Object.entries(parts)) {
                if (name === "record_index" || (positions && name === "clear_reserved_bits")) continue;
                part.control.value = positions ? String(positions.includes(name)) : "";
            }
            controls.dispatchEvent(new Event("change", {bubbles:true}));
        };
        const presetNames = {
            stereo: "Stereo", "4.0": "4.0", "5.0": "5.0", "7.0": "7.0",
            "5.1": "5.1 (Annex V)", "7.1": "7.1 (Annex V)",
            "linux-5.1": "5.1 (Linux/CTA-861-J)", "linux-7.1": "7.1 (Linux/CTA-861-J)",
            "legacy-5.1": "Legacy 5.1", "legacy-7.1": "Legacy 7.1",
            "annex-v-5.1": "Annex V 5.1", "annex-v-7.1": "Annex V 7.1",
        };
        for (const [key, positions] of Object.entries(ctx.catalog.speaker_layouts)) {
            const text = presetNames[key] || pretty(key);
            const target = key.startsWith("legacy-") || key.startsWith("annex-v-") ? legacyControls : controls;
            target.append(button(text, () => change(positions)));
        }
        controls.append(button("Reset speaker choices", () => change(null)));
        parts.fl_fr.el.before(controls);
        if (legacyControls.childElementCount) controls.after(cruDetails("Legacy / Annex V speaker presets", legacyControls));
    }

    function audioName(catalog, code, extension) {
        return code === 15 ? catalog.audio_extensions[extension] : catalog.formats[code];
    }

    function otherAudioForm(ctx) {
        const {payload, offset, assigned} = ctx.otherAudio;
        const mode = choices([["bytes","Three decimal bytes"],["other","Other (0)"],["extension","Extension"]],
            assigned ? "extension" : "bytes");
        mode.dataset.field = "other_audio_input";
        const el = node("div", {class:"ew-fields", oninput:clearGroupError},
            hint("New or changed unsupported formats are for offline drafts only. Use the named controls for codec settings."),
            labelled("Audio input", mode));
        const parts = [0,1,2].map(i => {
            const start = offset + i * 2;
            const initial = start < payload.length ? parseInt(payload.slice(start,start+2),16) : undefined;
            const part = generator("byte_"+(i+1), {type:"int",required:true}, ctx, initial);
            el.append(part.el);
            return part;
        });
        // CRU AudioFormatClass uses the high bits of bytes 1 and 2 to carry
        // channel bits 3 and 4 for both Other (0) and Extension descriptors.
        const [first, second, third] = offset === payload.length ? [7, 127, 0] : parts.map(part => part.read());
        const extended = ((first >> 3) & 15) === 15;
        const number = (name, value) => generator(name, {type:"int",required:true}, ctx, value);
        const channels = number("other_channels", 1 + ((first & 7) | ((first & 128) >> 4) | ((second & 128) >> 3)));
        const extension = number("other_extension", extended ? third >> 3 : 0);
        const flags = number("other_flags", extended ? 0 : third);
        const extFlags = number("extension_flags", extended ? third & 7 : 0);
        const rates = ctx.catalog.sample_rates.map((rate, bit) => [1 << bit, rate + " kHz"]);
        const selected = rates.filter(([bit]) => bit & second).map(([bit]) => bit);
        const samples = checkGroup("Sample rates", rates, selected);
        const allow = generator("allow_assigned", {type:"bool"}, ctx);
        const warning = node("small");
        allow.el.append(warning);
        el.append(extension.el, allow.el, channels.el, samples.el, flags.el, extFlags.el);
        const update = () => {
            for (const part of parts) part.el.hidden = mode.value !== "bytes";
            channels.el.hidden = samples.el.hidden = mode.value === "bytes";
            extension.el.hidden = extFlags.el.hidden = mode.value !== "extension";
            flags.el.hidden = mode.value !== "other";
            const name = audioName(ctx.catalog, 15, Number(extension.control.value));
            allow.control.value = "";
            allow.el.hidden = mode.value !== "extension" || !name;
            warning.textContent = name ? name + " uses codec-specific fields. CRU's channel and flag bits can have " +
                "different meanings here. Check the decoded bytes and correct any errors before use." : "";
        };
        mode.addEventListener("change", update);
        extension.control.addEventListener("input", update);
        update();
        const bounded = (part, low, high) => {
            const value = part.read();
            if (value < low || value > high) invalid(part.control, "Enter a decimal value from "+low+" to "+high+".");
            return value;
        };
        const encode = () => {
            if (mode.value === "bytes") return parts.map(part => bounded(part, 0, 255));
            const ext = mode.value === "extension";
            const count = bounded(channels, 1, 32) - 1;
            const mask = samples.read().reduce((value, bit) => value | bit, 0);
            return [
                (ext ? 120 : 0) | (count & 7) | ((count & 8) << 4),
                mask | ((count & 16) << 3),
                ext ? (bounded(extension, 0, 31) << 3) | bounded(extFlags, 0, 7) : bounded(flags, 0, 255),
            ];
        };
        return {el, read:() => {
            const bytes = encode();
            const code = (bytes[0] >> 3) & 15;
            const name = audioName(ctx.catalog, code, bytes[2] >> 3);
            const target = mode.value === "extension" ? extension : parts[code === 15 ? 2 : 0];
            if (name && (mode.value !== "extension" || allow.el.hidden || !allow.read())) {
                invalid(target.control, "Use the audio format controls for "+name+"." +
                    (mode.value === "extension" ? " For raw fields, select CRU encoding explicitly." : ""));
            }
            const sad = bytes.map(value => value.toString(16).padStart(2,"0")).join("");
            const data = payload.slice(0,offset) + sad + payload.slice(offset+6);
            if (data.length > 62) throw new Error("This audio list is full.");
            return {...ctx.fixed, wire:(0x20 + data.length / 2).toString(16) + data};
        }};
    }

    // CRU 1.5.3 AudioFormatClass.cpp, Formats and constructor. DRA has no named preset.
    const cruExtensionRates = {4:31, 5:31, 6:31, 8:31, 10:31, 11:127, 12:86, 13:127, 14:127, 15:31};
    // Keep CRU's control order even when the catalog arrives with alphabetized keys.
    const cruAudioFeatures = {
        frame_length_960:true, frame_length_1024:true, system_h:false, explicit_mps:false,
        low_complexity:true, baseline:true,
    };
    function fillAudioDefaults(catalog, parts, options, mask) {
        const fill = (part, value) => {
            if (part.el.hidden || part.control.disabled) return;
            part.control.value = String(value);
            part.control.dispatchEvent(new Event("input", {bubbles:true}));
        };
        fill(parts.sample_rates_khz, catalog.sample_rates.filter((_, bit) => mask & (1 << bit)).join(", "));
        fill(parts.channels, 8);
        fill(parts.bit_depths, "16, 20, 24");
        fill(parts.max_bitrate_kbps, 640);
        fill(parts.profile, 0);
        fill(parts.level, 0);
        fill(parts.format_flags, 0);
        for (const [key, part] of options) {
            if (Object.hasOwn(cruAudioFeatures, key)) fill(part, cruAudioFeatures[key]);
        }
    }

    function audioControls(ctx, parts, el) {
        const current = ctx.current || {};
        const flags = node("fieldset", {class:"ew-fields"});
        let options, lastCode, lastExt;
        const rawFlags = parts.format_flags.control;
        const format = parts.format_code, extension = parts.format_code_extension;
        const featureOrder = Object.keys(cruAudioFeatures);
        el.append(format.el, extension.el);
        let defaults, note, rateMask;
        if (ctx.operation === "add_audio_format") {
            defaults = button("Use compatibility defaults", () => fillAudioDefaults(ctx.catalog, parts, options, rateMask));
            note = node("small");
            el.append(cruDetails("Compatibility defaults", node("div", {class:"ew-inline ew-wide"}, defaults, note)));
        }
        const layout = parts.speaker_layout;
        const hasSpeakers = ctx.doc.extensions.some(ext => ext.records.some(row =>
            (ext.tag === 2 && row.tag === 4) || row.children.some(item => item.tag === 4)));
        const layoutNames = {
            "4.0": "4.0 Quadraphonic (FL/FR + rear)",
            "5.0": "5.0 Surround (FL/FR, FC + rear)",
            "5.1": "5.1 Surround — Annex V (bit 11 LS/RS)",
            "legacy-5.1": "5.1 Surround — CTA-861-J / Linux (0x0F)",
            "linux-5.1": "5.1 Surround — CTA-861-J / Linux (0x0F)",
            "annex-v-5.1": "5.1 Surround — Annex V (0x0807)",
            "7.0": "7.0 Surround (FL/FR, FC + rear pairs)",
            "7.1": "7.1 Surround — Annex V (bit 11 LS/RS)",
            "legacy-7.1": "7.1 Surround — CTA-861-J / Linux (0x4F)",
            "linux-7.1": "7.1 Surround — CTA-861-J / Linux (0x4F)",
            "annex-v-7.1": "7.1 Surround — Annex V (0x080F)",
        };
        const layoutChannels = {"4.0": 4, "5.0": 5, "5.1": 6, "legacy-5.1": 6, "linux-5.1": 6, "annex-v-5.1": 6,
            "7.0": 7, "7.1": 8, "legacy-7.1": 8, "linux-7.1": 8, "annex-v-7.1": 8};
        for (const item of layout.control.options) {
            if (item.value && layoutNames[item.value]) item.text = layoutNames[item.value];
        }
        layout.control.options[0].text = "Do not add a layout";
        layout.el.append(node("small", {}, "Adds four bytes for multichannel LPCM (4–8 channels). Check speaker positions on the receiver."));
        el.append(parts.channels.el, layout.el, parts.level.el, parts.sample_rates_khz.el, parts.bit_depths.el,
            parts.max_bitrate_kbps.el, parts.format_flags.el, parts.profile.el, flags);
        if (parts.position) el.append(parts.position.el);
        const update = () => {
            const code = Number(format.control.value || current.format_code);
            const ext = code === 15 ? Number(extension.control.value || current.format_code_extension) : null;
            const channels = Number(parts.channels.control.value || current.channels);
            const hasMatching = Object.values(layoutChannels).includes(channels);
            layout.el.hidden = hasSpeakers || !hasMatching || (code !== 1 && ext !== 13);
            for (const item of layout.control.options) {
                item.disabled = !!item.value && layoutChannels[item.value] !== channels;
                item.hidden = item.disabled;
            }
            if (layout.el.hidden || layout.control.selectedOptions[0]?.disabled) layout.control.value = "";
            if (code === lastCode && ext === lastExt) return;
            const nextMask = code === 15 ? (cruExtensionRates[ext] ?? 127) : 127;
            if (defaults) {
                rateMask = code === 15 ? cruExtensionRates[ext] : code >= 1 && code <= 14 ? 127 : 0;
                defaults.disabled = !rateMask;
                note.textContent = ext === 7 ? "No preset available for DRA." :
                    !rateMask ? "Choose an audio format first." :
                    (code === 1 || ext === 13) ? "Multichannel LPCM requires a speaker allocation." :
                    "Check that your display or receiver supports these settings.";
            }
            const allowedRates = (ctx.catalog.sample_rates || []).filter((_, bit) => nextMask & (1 << bit));
            if (parts.sample_rates_khz?.control) {
                const rateCtrl = parts.sample_rates_khz.control;
                if (lastCode !== undefined && rateCtrl.value.trim()) {
                    const allowedSet = new Set(allowedRates.map(Number));
                    const filtered = rateCtrl.value
                        .split(",")
                        .map(s => s.trim())
                        .filter(s => s && allowedSet.has(Number(s)));
                    rateCtrl.value = filtered.join(", ");
                }
                rateCtrl.placeholder = nextMask !== 127 && allowedRates.length ?
                    "Allowed: " + allowedRates.join(", ") :
                    "Leave unchanged";
            }
            // The same numeric bits can mean unrelated features in another codec.
            if (lastCode !== undefined) rawFlags.value = "";
            lastCode = code;
            lastExt = ext;
            rawFlags.placeholder = code === current.format_code && ext === current.format_code_extension &&
                current.format_flags != null ? "Current " + current.format_flags : "Default 0";
            const keys = Object.keys(ctx.catalog.audio_codec_flags[ext] || {});
            keys.sort((a, b) => featureOrder.indexOf(a) - featureOrder.indexOf(b));
            extension.el.hidden = code !== 15;
            parts.channels.el.hidden = [11,12,14].includes(ext);
            parts.level.el.hidden = ext !== 11;
            parts.profile.el.hidden = code !== 14;
            parts.max_bitrate_kbps.el.hidden = !(code >= 2 && code <= 8);
            parts.bit_depths.el.hidden = code !== 1 && ext !== 13;
            parts.format_flags.el.hidden = !(code >= 9 && code <= 13 || [7,12,14].includes(ext));
            flags.hidden = !keys.length;
            flags.replaceChildren(node("legend", {}, "Audio features"));
            options = keys.map(key => {
                const part = generator(key, {type:"bool"}, ctx);
                if (ext === current.format_code_extension) {
                    part.control.options[0].text = current.codec_flags[key] ? "Current Yes" : "Current No";
                }
                flags.append(part.el);
                return [key,part];
            });
        };
        format.control.addEventListener("change", update);
        extension.control.addEventListener("change", update);
        parts.channels.control.addEventListener("input", update);
        update();
        parts.codec_flags = {el:flags, read:() => {
            const values = options.map(([key,part]) => [key,part.read()]).filter(([,value]) => value !== undefined);
            return values.length ? Object.fromEntries(values) : undefined;
        }};
    }

    function brightnessForm(ctx) {
        const {operation, catalog, fixed = {}, initial = {}, current = {}} = ctx;
        const el = node("div", {class:"ew-fields"},
            hint("The minimum and suggested maximum apply to the full screen. Use positive values that fit exactly " +
                "in a 16-bit float, such as 0.125 or 300 cd/m²."),
            hint(fixed.create ? "Leave a limit blank to mark it as unspecified." :
                "Leave a field blank to keep its value. Select “Set to unspecified” to clear just that limit."));
        const names = ["min_sdr_luminance","max_suggested_sdr_luminance","max_boost_sdr_luminance"];
        const limits = names.map(name => {
            const part = generator(name, catalog.operations[operation].params[name], ctx, initial[name]);
            part.control.placeholder = current[name] == null ? "Unspecified" : "Current " + current[name];
            el.append(part.el);
            if (fixed.create) return {name,part};
            const clear = node("input", {type:"checkbox", "aria-label":"Set to unspecified · " + labelOf(name)});
            clear.dataset.field = "clear_" + name;
            clear.checked = initial[clear.dataset.field] === true;
            part.control.disabled = clear.checked;
            clear.addEventListener("change", () => { part.control.disabled = clear.checked; });
            el.append(node("label", {class:"ew-toggle"}, clear, "Set to unspecified"));
            return {name,part,clear};
        });
        return {el, read:() => {
            const params = {...fixed};
            for (const {name,part,clear} of limits) {
                if (clear?.checked) params["clear_" + name] = true;
                else if (part.control.value.trim()) params[name] = part.read();
            }
            return params;
        }};
    }

    function ctaListSpace(ext, collection, kind) {
        // CTA payloads stop at 31 bytes. A new list also needs its tag/length
        // byte and, for a 4:2:0-only list, the extended tag. Embedded records
        // draw from the free bytes of their containing DisplayID section.
        const rows = collection == null ? ext.records : ext.records[collection].children;
        const restricted = kind === "y420", audio = kind === "audio";
        const lists = rows.filter(r => restricted ? r.tag === 7 && r.payload.startsWith("0e") :
            r.tag === (audio ? 1 : 2));
        const free = ext.tag === 2 && ext.decoded?.revision !== 3 ? 0 : ext.free;
        const stride = audio ? 3 : 1;
        const newBytes = stride + (restricted ? 2 : 1);
        const create = free >= newBytes;
        const fits = row => free >= stride && row.payload.length / 2 + stride <= 31;
        // Automatic appends only to the last matching list or a new one.
        const automatic = create || (lists.length > 0 && fits(lists.at(-1)));
        return {fits, create, automatic, newBytes, available:create || lists.some(fits)};
    }

    function listDestination(ctx) {
        const {operation, fixed = {}, ext, collection} = ctx;
        const did = operation === "add_displayid_timing" ||
            (operation === "program_timing" && fixed.target === "displayid");
        const audio = operation === "add_audio_format";
        if (did && fixed.create && ext?.decoded?.version_major === 1) {
            const control = choices([["new","Revision 0"],["cru-type-i","Revision 1 (legacy compatibility)"]], "new");
            control.dataset.field = "list_target";
            return {el:labelled("Type I list revision", control), control,
                read:() => control.value === "cru-type-i" ? {cru_type_i:true} : {}};
        }
        if (!ext || fixed.y420_only || (!did && !audio && operation !== "add_video_mode") ||
            ["create","record_index","index","position","replace_index"].some(key => Object.hasOwn(fixed,key))) {
            return null;
        }
        const records = collection == null ? ext.records : ext.records[collection].children;
        const type7 = did && ext.decoded.version_major === 2;
        const tag = did ? (type7 ? 34 : 3) : (audio ? 1 : 2);
        const stride = did ? 20 : (audio ? 3 : 1);
        const space = did ? null : ctaListSpace(ext, collection, audio ? "audio" : "video");
        const control = choices([["","Automatic"],["new","New list"]], "");
        control.dataset.field = "list_target";
        if (did && !type7) control.append(option("cru-type-i", "New list (Type I revision 1, legacy)"));
        for (const r of records) {
            if (r.tag !== tag || did && !(type7 ? [0,1,2,9,10] : [0,1]).includes(r.revision)) continue;
            const count = r.payload.length / (2 * stride);
            if (!Number.isInteger(count)) continue;
            const full = space && !space.fits(r);
            const name = "Record " + (r.index + 1) + " · " + count + (count === 1 ? " entry" : " entries");
            const item = option(r.index, name + (full ? " · full" : ""));
            item.disabled = full;
            control.append(item);
        }
        if (space) {
            control.options[1].disabled = !space.create;
            if (!space.automatic) {
                control.options[0].disabled = true;
                control.options[0].text = "Choose a list with space";
                control.selectedIndex = 0;
            }
        }
        return {el:labelled("Destination list", control), control, read:() => {
            if (control.selectedIndex < 0 || control.selectedOptions[0].disabled) {
                invalid(control,"Select a destination list.");
            }
            if (control.value === "new") return {create:true};
            if (control.value === "cru-type-i") return {create:true,cru_type_i:true};
            return control.value ? {record_index:Number(control.value)} : {};
        }};
    }

    function cruTileForm(ctx) {
        const base = ctx.doc.base;
        const modern = ctx.ext.decoded.version_major === 2;
        const first = base.detailed_timings[0] || shell.workspace.originalDocument()?.base.detailed_timings[0];
        const creating = ctx.fixed.create;
        // CRU uses the three PNP characters as bytes even in the 2.x vendor field.
        const pnp = base.manufacturer_id;
        const letters = /^[A-Z]{3}$/.test(pnp);
        const maker = !modern && letters ? pnp : Array.from(pnp,c=>c.charCodeAt(0).toString(16)).join("").toUpperCase();
        const t = creating ? {
            columns:1, rows:1, column:0, row:0, tile_width:first?.h_active ?? 1024,
            tile_height:first?.v_active ?? 768, manufacturer:maker,
            product_code:base.model_code, serial_number:base.serial_number,
            single_enclosure:true, single_tile_behavior:1, partial_tile_behavior:1,
            pixel_multiplier:0, top_bezel:0, bottom_bezel:0, left_bezel:0, right_bezel:0,
        } : ctx.current;
        const el = node("div",{class:"ew-fields"});
        const parts = {};
        const field = (name, label, input, read) => {
            el.append(labelled(label,input));
            input.dataset.field = name;
            parts[name] = () => read(input);
        };
        const integer = (name,label,value,low,high) => {
            const input = node("input",{type:"text",inputMode:"numeric",value:value ?? ""});
            field(name,label,input,control=>{
                if (name === "serial_number" && !control.value.trim()) return 0;
                const n = numeric(control,true,label);
                if (n < low || n > high) invalid(control,label+" must be "+low+"–"+high+".");
                return n;
            });
        };
        el.append(hint("A blank serial writes zero." + (modern ?
            " Enter a positive serial for checked export." : " DisplayID 1.x allows zero.")));
        if (creating && !first)
            el.append(hint("No detailed timing in the base EDID. Check CRU’s default size of 1024 × 768 before saving."));
        if (creating && !letters)
            el.append(hint("Invalid base manufacturer ID. The vendor field shows its three decoded bytes in hex."));
        field("manufacturer",modern ? "Vendor ID (6 hex digits)" : "Vendor ID (3 letters or 6 hex digits)",
            node("input",{type:"text",value:t.manufacturer.replaceAll("-","")}), input=>{
                const id = input.value.trim().toUpperCase();
                if (!/^[0-9A-F]{6}$/.test(id) && (modern || !/^[A-Z]{3}$/.test(id))) {
                    invalid(input,modern ? "Use six hexadecimal digits." : "Use three letters or six hexadecimal digits.");
                }
                return id;
            });
        const productField = productCodeField("0x" + t.product_code.toString(16).toUpperCase().padStart(4,"0"), {
            label: "Product ID", tooltipKey: "product_code", required: true, fieldName: "product_code",
        });
        el.append(productField.el);
        parts.product_code = () => productField.read();
        integer("serial_number","ID serial number",t.serial_number || "",1,4294967295);
        field("single_enclosure","Physical enclosures",
            choices([[true,"Single"],[false,"Multiple"]],t.single_enclosure),input=>input.value==="true");
        const atPosition = [[1,"Display at tile location"],[0,"Other"]];
        const single = t.single_tile_behavior, multiple = t.partial_tile_behavior;
        field("single_tile_behavior","Single-tile behavior",
            choices([atPosition[0],[2,"Scale to fit display"],[3,"Clone to other tiles"],atPosition[1]],single>3?0:single),
            input=>Number(input.value));
        field("partial_tile_behavior","Multiple-tile behavior",choices(atPosition,multiple>1?0:multiple),
            input=>Number(input.value));
        if (single>3 || multiple>1) el.append(hint("CRU resets unknown behavior codes to Other on save."));
        el.append(hint("Columns and rows start at 1. The upper-left tile is column 1, row 1."));
        integer("columns","Columns",t.columns,1,64);
        integer("rows","Rows",t.rows,1,64);
        integer("column","Tile column",t.column+1,1,64);
        integer("row","Tile row",t.row+1,1,64);
        integer("tile_width","Tile width (pixels)",t.tile_width,1,65536);
        integer("tile_height","Tile height (pixels)",t.tile_height,1,65536);
        el.append(hint("Bezel width in pixels equals the value times the multiplier divided by 10."+
            (modern ? " A single enclosure requires a pixel multiplier for checked export." :
                " Multiple enclosures require a pixel multiplier for checked export.")));
        integer("pixel_multiplier","Pixel multiplier",t.pixel_multiplier,0,255);
        for (const edge of ["top","bottom","left","right"]) {
            const key = edge+"_bezel";
            integer(key,labelOf(key),t[key],0,255);
        }
        return {el,read:()=>{
            const values = {...ctx.fixed,cru_layout:true};
            for (const [key,read] of Object.entries(parts)) values[key] = read();
            return values;
        }};
    }

    function tileForm(ctx) {
        const selected = ctx.fixed.reviewed_tile;
        const reserved = ctx.ext.records.some(r=>(!selected || r.index===ctx.fixed.record_index) &&
            (r.tag===0x28 || r.tag===0x12) && (parseInt(r.payload.slice(0,2),16)&0x20));
        // Native edits preserve legacy capability bits. DisplayID 2.x requires bit 5 clear.
        const repair = !ctx.fixed.create && (selected || !ctx.ext.decoded.tiled_topology ||
            (reserved && ctx.ext.decoded.version_major===2));
        const mode = choices([["native","DisplayID fields"],["cru","Legacy compatibility fields"]],repair?"cru":"native");
        mode.dataset.field = "tile_layout";
        mode.disabled = Boolean(selected);
        const modeRow = labelled("Tile editor",mode);
        const compat = cruDetails("Compatibility layout options", modeRow);
        if (repair || selected) compat.open = true;
        const el = node("div",{},compat);
        const confirm = ctx.confirmTileLoss && node("input",{type:"checkbox",id:"confirm-tile-loss"});
        const forms = {};
        const buildNative = () => {
            const baseCtx = {...ctx, omit:[...(ctx.omit || []),"cru_layout"]};
            const cur = ctx.current || {};
            const initial = {...(ctx.initial || {})};
            if (cur.column != null && initial.column == null) initial.column = cur.column + 1;
            if (cur.row != null && initial.row == null) initial.row = cur.row + 1;
            const form = genericForm({...baseCtx, initial});
            for (const key of ["column", "row"]) {
                const input = form.el.querySelector('[data-field="' + key + '"]');
                if (!input) continue;
                const labelEl = input.closest("label")?.querySelector("span");
                if (labelEl) labelEl.textContent = (key === "column" ? "Tile column (1–64)" : "Tile row (1–64)") +
                    (ctx.fixed.create ? " *" : "");
                input.setAttribute("aria-label", key === "column" ? "Tile column (1–64)" : "Tile row (1–64)");
                input.placeholder = ctx.fixed.create ? "1–64" : "Current " + ((cur[key] ?? 0) + 1);
            }
            const origRead = form.read;
            return {el: form.el, read: () => {
                const params = origRead();
                for (const key of ["column", "row"]) {
                    if (params[key] !== undefined) {
                        const input = form.el.querySelector('[data-field="' + key + '"]');
                        if (params[key] < 1 || params[key] > 64) {
                            invalid(input, (key === "column" ? "Tile column" : "Tile row") + " must be 1–64.");
                        }
                        params[key] = params[key] - 1;
                    }
                }
                return params;
            }};
        };
        const show = () => {
            const form = forms[mode.value] ??= mode.value === "cru" ?
                cruTileForm(ctx) : buildNative();
            el.replaceChildren(compat);
            if (selected) el.append(hint(ctx.reviewNote));
            if (confirm) el.append(node("label",{class:"ew-inline"},confirm,"Replace the tile header and discard any trailing bytes"));
            if (reserved && mode.value==="cru") el.append(hint("Saving clears reserved tile capability bit 5."));
            el.append(form.el);
        };
        mode.addEventListener("change",show);
        show();
        return {el,read:()=>{
            if (confirm && !confirm.checked) invalid(confirm,"Confirm the tile bytes that will be replaced or discarded.");
            return forms[mode.value].read();
        }};
    }

    function deviceIdForm(base) {
        const id = node("input", {type:"text", autocomplete:"off", spellcheck:false,
            value:base.manufacturer_id+base.model_code.toString(16).toUpperCase().padStart(4,"0")});
        id.dataset.field = "cru_device_id";
        const allow = node("input",{type:"checkbox"});
        allow.dataset.field = "allow_nonletters";
        const confirm = node("label",{class:"ew-inline ew-wide"},allow,
            "Allow reserved manufacturer codes for this offline draft");
        const el = node("div",{class:"ew-fields"},labelled("Device ID",id),
            hint("Enter three manufacturer letters and four hexadecimal digits, such as DEL40A8. " +
                "The numeric serial stays unchanged."),confirm);
        const value = () => id.value.trim().replace(/[a-z]/g,c=>c.toUpperCase());
        const update = () => {
            allow.checked = false;
            confirm.hidden = !/^[@-_]{3}[0-9A-F]{4}$/.test(value()) || /^[A-Z]{3}/.test(value());
        };
        id.addEventListener("input",update);
        update();
        return {el, read:() => {
            const manufacturer_id = value();
            if (!/^[@-_]{3}[0-9A-F]{4}$/.test(manufacturer_id))
                invalid(id,"Enter three PNP characters followed by four hexadecimal digits.");
            const params = {manufacturer_id, cru_device_id:true};
            if (!/^[A-Z]{3}/.test(manufacturer_id)) {
                if (!allow.checked) invalid(allow,"Confirm reserved manufacturer codes for an offline draft.");
                params.allow_nonletters = true;
            }
            return params;
        }, reviewNote:params => "Device ID " + params.manufacturer_id + ". " +
            (params.allow_nonletters ? "Reserved manufacturer codes require an offline draft." :
                "A changed device ID prevents applying this file to the original display.")};
    }

    function genericForm(ctx) {
        if (ctx.cruDevice) return deviceIdForm(ctx.doc.base);
        if (ctx.otherAudio) return otherAudioForm(ctx);
        if (ctx.operation === "set_displayid_brightness") return brightnessForm(ctx);
        if (ctx.operation === "set_y420_capability_map") return y420MapForm(ctx);
        if (ctx.operation === "set_video_preferences") return videoPreferencesForm(ctx);
        if (ctx.operation === "set_dolby_vision") return dolbyVisionForm(ctx);
        if (ctx.operation === "set_room_configuration") return roomConfigForm(ctx);
        if (ctx.operation === "set_hdmi_audio") return hdmiAudioForm(ctx);
        if (ctx.operation === "set_displayid_parameters") return displayIdParamsForm(ctx);
        if (ctx.operation === "set_infoframes") return infoframesForm(ctx);
        if (ctx.operation === "set_displayid_timing" || ctx.operation === "set_cta_type7") return displayIdTimingForm(ctx);
        if (ctx.operation === "set_displayid_compact_timing") return displayIdCompactTimingForm(ctx);
        if (ctx.operation === "set_displayid_interface") return displayIdInterfaceForm(ctx);
        if (ctx.operation === "set_display_device") return displayDeviceForm(ctx);
        if (ctx.operation === "set_speaker_allocation") return speakerAllocationForm(ctx);
        if (ctx.operation === "set_colorimetry") return colorimetryForm(ctx);
        const {operation, doc, catalog, fixed = {}, initial = {}, current = {}} = ctx;
        const spec = catalog.operations[operation];
        const el = node("div", {class:"ew-fields"});
        const parts = {};
        if (explain[operation]) el.append(hint(explain[operation]));
        const destination = listDestination(ctx);
        if (destination) el.append(destination.el);
        const tile = operation === "set_displayid_tiled_topology";
        if (tile) {
            el.append(hint(ctx.ext?.decoded?.version_major === 2 ?
                "Use a manufacturer OUI such as 01-23-45. The serial number must be positive. " +
                "A single enclosure requires a pixel multiplier of 1–255, even with zero bezels." :
                "Enter three uppercase letters for the manufacturer. DisplayID 1.x allows a serial number of zero. " +
                "Multiple enclosures require a pixel multiplier of 1–255, even with zero bezels."));
            el.append(hint("Bezel width in pixels equals the value times the multiplier divided by 10."));
        }
        const replace = operation === "replace_extensions";
        const extensions = operation === "copy_extensions" || replace;
        if (operation === "copy_resolutions" || operation === "resolve_defaults" || extensions) {
            const accept = operation === "copy_resolutions" ? document.getElementById("file-input").accept :
                extensions ? ".inf,.dat" : ".bin,.dat,.txt,.csv,.inf,.hex,.edid,.exe";
            const file = node("input", {type:"file", accept});
            if (operation === "resolve_defaults" || extensions) {
                const field = labelled(extensions ? "Extension-only INF or DAT file" : "CRU override file", file);
                field.classList.add("ew-wide");
                el.append(hint(replace ?
                    "Replace every extension override. Use an indexed INF or DAT without a base block. " +
                    (ctx.modelProfile ? "Supply every block. A profile cannot fill gaps. " : "Gaps use the original display. ") +
                    "The last supplied block or HDMI count sets the length. " +
                    "This can remove trailing blocks and earlier extension edits. The working base stays in place." :
                    extensions ? "Choose a file with complete extension blocks and no base block. Each block must match the "
                    + "position, type and revision in the original. Check compatibility before using these settings." :
                    "Use a CRU override from this display. Missing or blank extension blocks come from "
                    + "the same positions in the loaded original. The override supplies the base and all other blocks."),field);
                return {el,read:()=>{
                    if (!file.files.length) invalid(file,extensions ? "Select an INF or DAT file." : "Select a CRU override file.");
                    return file.files[0];
                }};
            }
            const match = choices([[false,"Keep both when present"],[true,"Match fields in source file"]],false);
            match.dataset.field = "match_descriptors";
            const mask = node("input",{type:"checkbox",id:"copy-cru-mask"});
            const defaults = ctx.modelProfile ? null : node("input",{type:"checkbox",id:"copy-resolve-defaults"});
            let previous = match.value, restored = [], profileNote;
            mask.addEventListener("change", () => {
                if (mask.checked) previous = match.value;
                match.value = mask.checked ? "true" : previous;
                match.disabled = mask.checked;
            });
            el.append(labelled(labelOf("source"),file), labelled("Name and serial text",match),
                hint("Text always comes from this display. Matching omits a field if the source leaves it out."));
            const cruCopyOpts = cruDetails("Compatibility import options",
                node("label",{class:"ew-inline"},mask,"Match legacy 11-mode established list and descriptor order"),
                hint("Match source fields, pack range, name and serial after timings, and keep the 11-mode established subset. This clears manufacturer timing bits."));
            if (defaults) cruCopyOpts.append(
                node("label",{class:"ew-inline"},defaults,"Resolve original extensions first"),
                hint("For a partial override, open the matching original before copying. " +
                    "Use Open file to load a complete EDID with its own identity."));
            else cruCopyOpts.append(hint("Open an independent original EDID to resolve default blocks."));
            el.append(cruCopyOpts);
            return {el, get restored(){return restored;}, get profileNote(){return profileNote;}, read:async () => {
                if (!file.files.length) invalid(file,"Select an EDID file to import.");
                const params = {match_descriptors:match.value === "true"};
                if (mask.checked) params.cru_mask = true;
                restored = [];
                profileNote = null;
                if (defaults?.checked) {
                    const review = await shell.workspace.prepareDefaults(file.files[0]);
                    restored = review.data.restored_blocks;
                    return {source:review.data.edid_hex,restored_blocks:restored,...params};
                }
                const result = await shell.workspace.readDocumentFile(file.files[0]);
                profileNote = result.profileNote;
                return {source:result.edid_hex,...params};
            }};
        }
        let optional = false;
        for (const [name, specField] of Object.entries(spec.params)) {
            const tileRequired = tile && fixed.create && ["columns","rows","column","row","tile_width","tile_height",
                "manufacturer","product_code","serial_number"].includes(name);
            const field = tileRequired ? {...specField,required:true,nullable:false} :
                ctx.required?.includes(name) ? {...specField,required:true} : specField;
            if (Object.hasOwn(fixed,name) || name === "extension_index") continue;
            if (name === "allow_unassigned" && videoSlot(operation)) continue;
            if (name === "cru_packing" && operation === "set_dsc_max_chunk_bytes") continue;
            if (name === "y420_only" && operation.endsWith("_video_mode")) continue;
            if (name === "cru_type_i" || name === "allow_partial_base") continue;
            if (destination && (name === "create" || name === "record_index")) continue;
            if (name === "codec_flags" || name === "layout" && operation === "set_speaker_allocation") continue;
            if (operation === "set_colorimetry" && /^md[123]$/.test(name) && !current[name]) continue;
            if (operation === "set_colorimetry" && name === "allow_unassigned" &&
                current.md1 && current.md2 && current.md3) continue;
            if (name === "h_blanking" && spec.params.h_blank || name === "v_blanking" && spec.params.v_blank) continue;
            if (name === "manual" || name === "polarity" && operation === "add_resolution_preset") continue;
            if (operation === "set_manufacturer_id" && name !== "manufacturer_id") continue;
            if (operation === "set_established_timings" && name === "cru_mask") continue;
            if (ctx.omit?.includes(name)) continue;
            if (operation === "set_base_features" && !doc.base.features?.video_input?.is_digital &&
                ["digital_interface","digital_bit_depth","dfp_compatible"].includes(name)) continue;
            if (operation === "set_base_features" && doc.base.features?.video_input?.is_digital &&
                ["analog_level","blank_to_black_setup","separate_sync","composite_sync","sync_on_green","serration"].includes(name)) continue;
            if (name === "create" && ctx.hideCreate) continue;
            if (name === "record_index" && ctx.hideRecord) continue;
            if (["digital_interface","digital_bit_depth","preferred_timing_native","continuous_frequency","model_year"]
                .includes(name) && doc.base.edid_revision < 4 && operation === "set_base_features") continue;
            if (name === "dfp_compatible" && (doc.base.edid_version !== 1 || doc.base.edid_revision !== 3)) continue;
            if (name === "default_gtf" && doc.base.edid_revision >= 4) continue;
            if (name === "gamma_unspecified" && operation === "set_base_features" && doc.base.edid_revision < 3) continue;
            if (name === "clear_luminance" && ctx.ext?.decoded?.version_major === 1) continue;
            if (name === "clear_model_year" && ctx.ext?.decoded?.version_major !== 2 && operation === "set_displayid_product_identity") continue;
            if (operation === "set_hdmi_latency" && name === "unknown") continue;
            if (operation === "set_hdr_static" && /^clear_/.test(name)) continue;
            if (!field.required) optional = true;
            const start = initial[name] ?? (field.required ? current[name] : undefined);
            const part = generator(name, field, ctx, start);
            if (name === "cru_packing") part.el.append(node("small", {}, legacyHdmi(operation) ?
                "Recover space from empty trailing HDMI fields. Latency pairs and unknown bytes stay intact." :
                "Compact optional DSC fields. A missing chunk becomes 1 KiB with DSC on. Empty trailing groups are removed."));
            if (operation === "set_hdmi_latency" && name.endsWith("_supported"))
                part.control.append(option("unknown", "Unknown latency"));
            const value = current[name] ?? field.default;
            if (!field.required && start == null && value != null && typeof value !== "object") {
                const label = current[name] == null ? "Default " : "Current ";
                const readable = typeof value === "boolean" ? (value ? "Yes" : "No") : String(value);
                const selected = Array.from(part.control?.options || []).find(o => o.value === String(value));
                const status = label + (selected?.text || readable);
                if (part.control?.tagName === "SELECT") part.control.options[0].text = status;
                else if (part.control) part.control.placeholder = status;
            }
            el.append(part.el);
            parts[name] = part;
        }
        if ((operation === "add_hdmi_forum" || operation === "add_hdmi_support") && parts.cru_defaults) {
            const freeBytes = ctx.ext?.free;
            if (typeof freeBytes === "number" && freeBytes < 8) {
                parts.cru_defaults.control.value = "false";
                parts.cru_defaults.control.disabled = true;
                parts.cru_defaults.el.append(node("small", {class: "workspace-warning"},
                    operation === "add_hdmi_forum" ?
                        "Requires 8 bytes free in this CTA extension (" + freeBytes + " free) regardless of compatibility defaults. Free space first." :
                        "Requires at least 8 bytes free in this CTA extension (" + freeBytes + " free). Leave disabled or free space first."));
            }
        }
        if (operation === "set_displayid_product_identity" && parts.clear_model_year && parts.model_year) {
            const clearBox = node("input", {type: "checkbox", "aria-label": labels.clear_model_year});
            clearBox.dataset.field = "clear_model_year";
            const clearWrap = node("label", {class: "ew-toggle"}, clearBox, labels.clear_model_year);
            parts.clear_model_year.el.replaceWith(clearWrap);
            const syncYear = () => {
                const weekVal = parts.week?.control.value.trim() || String(current.week ?? "");
                const blocked = weekVal === "255";
                clearBox.disabled = blocked;
                if (blocked) clearBox.checked = false;
                parts.model_year.control.disabled = clearBox.checked;
                if (clearBox.checked) parts.model_year.control.value = "";
            };
            clearBox.addEventListener("change", syncYear);
            parts.week?.control.addEventListener("input", syncYear);
            syncYear();
            parts.clear_model_year = {el: clearWrap, control: clearBox, read: () => clearBox.checked ? true : undefined};
        }
        if (operation === "set_hdmi_vics") {
            hdmiVicRows(catalog, parts.vics, parts.allow_repeats.control);
            parts.add_missing_tv.el.append(node("small", {}, "Append the matching TV codes in HDMI list order. " +
                "Existing TV modes stay in place. Check support on the display before use."));
        } else if (parts.allow_repeats) parts.allow_repeats.el.append(node("small", {},
            "New repeats within one list require an offline draft. A VIC cannot be in both an ordinary " +
            "and a 4:2:0-only list."));
        if (operation === "set_hdmi_tmds_clock" || operation === "set_max_tmds_character_rate") {
            const clock = parts.clock_mhz || parts.rate_mhz;
            const preset = parts.clock_mhz ? 340 : 600;
            const fill = value => {
                clock.control.value = String(value);
                clock.control.dispatchEvent(new Event("input", {bubbles:true}));
            };
            clock.el.after(node("div", {class:"ew-inline"},
                button("Standard max ("+preset+" MHz)", () => fill(preset)),
                button("Clear maximum", () => fill(0))));
        }
        if (operation === "set_base_features" && parts.gamma) {
            parts.gamma.el.append(node("small", {},
                "Range 1.00–3.54 in 0.01 steps. Clearing gamma in EDID 1.4 requires transfer data in an extension. Values other than 2.20 clear sRGB default."));
        }
        if (operation === "set_display_range_limits" && parts.formula_data) {
            const box = cruDetails("Secondary GTF / CVT formula bytes");
            parts.formula_data.el.before(box);
            box.append(parts.formula_data.el);
        }
        const compatItems = [];
        for (const name of ["cru_packing", "clear_reserved_bits", "allow_repeats", "allow_unassigned"]) {
            if (parts[name]) compatItems.push(parts[name].el);
        }
        if (compatItems.length) {
            el.append(cruDetails("Compatibility / offline draft options", ...compatItems));
        }
        if (operation === "set_dolby_vision") {
            const payload = parts.payload.control;
            const flags = [parts.global_dimming, parts.yuv422_12bit].map(({control}) => {
                const option = control.options[0];
                return {option, original:option.text};
            });
            const targets = [parts.target_min_pq, parts.target_max_pq].map(({el,control}) =>
                ({el, control, original:control.placeholder}));
            const update = () => {
                // A complete replacement determines the layout, even when the original was version 1.
                const hex = payload.value.replace(/\s+/g,"");
                const bytes = hex.length / 2;
                const version = parseInt(hex.slice(6,8),16) >> 5;
                const pq = hex ? /^46d000(?:[\da-f]{2})+$/i.test(hex) &&
                    (version === 0 && bytes === 20 || version === 2 && bytes >= 10 && bytes <= 30) :
                    current.version === 0 || current.version === 2;
                const source = hex ? "Use payload value" : "";
                for (const {option,original} of flags) option.text = source || original;
                for (const {el,control,original} of targets) {
                    control.placeholder = source || original;
                    el.hidden = control.disabled = !pq;
                    if (!pq) {
                        control.value = "";
                        control.removeAttribute("aria-invalid");
                    }
                }
            };
            payload.addEventListener("input", update);
            update();
        }
        const readCode = videoSlot(operation) ? videoByteFields(ctx, parts, current) :
            operation === "set_dsc_max_chunk_bytes" ? chunkCodeFields(ctx, parts, current) : null;
        const nativeX = operation === "set_displayid_formula" && fixed.timing_type === 10;
        if (nativeX || operation === "set_cta_type10") {
            const select = parts.method.control;
            const interval = parts.min_vblank_us;
            if (!current.method) select.options[0].text = "Default CVT-RB3";
            const update = () => {
                const method = select.value || current.method || "cvt-rb3";
                const rb2 = method === "cvt-rb2", rb3 = method === "cvt-rb3";
                parts.h_blank.el.hidden = parts.early_vsync.el.hidden = !rb3;
                (parts.alternate_rate || parts.video_optimized).el.hidden = !rb2;
                interval.el.hidden = !(rb3 || nativeX && rb2);
                const menu = interval.control;
                for (const item of menu.options) {
                    if (item.value) item.disabled = item.hidden = rb2 && !["300","460"].includes(item.value);
                }
                if (menu.selectedOptions[0]?.disabled) menu.value = "";
                menu.options[0].text = method === current.method && current.min_vblank_us != null ?
                    "Current " + current.min_vblank_us + " µs" : "Default 460 µs";
            };
            select.addEventListener("change", update);
            update();
        }
        if (["set_cta_type8","set_displayid_codes"].includes(operation)) timingCodes(ctx,parts);
        if (operation === "set_speaker_allocation") speakerPresets(ctx, parts);
        if (operation === "set_video_capability" && fixed.record_index == null) {
            parts.ce_overunderscan.el.before(button("Use standard video capability defaults", () => {
                for (const name of ["ce_overunderscan","it_overunderscan","pt_overunderscan"])
                    parts[name].control.value = "0";
                parts.qs.control.value = parts.qy.control.value = "true";
                el.dispatchEvent(new Event("change", {bubbles:true}));
            }));
        }
        let clearHdr;
        const hdrClears = {};
        const hdrClearWraps = {};
        if (operation === "set_hdr_static") {
            const lumNote = hint("Peak and frame-average accept 50–12,525.72 cd/m². Minimum luminance is encoded relative to the rounded peak byte (must be > 0 and ≤ 1% of peak).");
            parts.max_luminance_cd_m2.el.before(lumNote);
            const clearDefs = [
                ["clear_max_luminance", "max_luminance_cd_m2", "Clear peak luminance"],
                ["clear_max_frame_avg_luminance", "max_frame_avg_luminance_cd_m2", "Clear frame-average peak luminance"],
                ["clear_min_luminance", "min_luminance_cd_m2", "Clear minimum luminance"],
                ["clear_ictcp", null, "Also clear ICtCp flag in Colorimetry"],
            ];
            for (const [flagName, targetKey, text] of clearDefs) {
                const cb = node("input", {type: "checkbox", "aria-label": text});
                cb.dataset.field = flagName;
                const wrap = node("label", {class: "ew-toggle"}, cb, text);
                hdrClears[flagName] = cb;
                hdrClearWraps[flagName] = wrap;
                if (targetKey && parts[targetKey]) {
                    cb.addEventListener("change", () => {
                        parts[targetKey].control.disabled = cb.checked;
                        if (cb.checked) parts[targetKey].control.value = "";
                    });
                    parts[targetKey].el.after(wrap);
                } else {
                    el.append(wrap);
                }
            }
            if (current.canClearLuminance) {
                clearHdr = node("input", {type:"checkbox", "aria-label": "Clear all optional luminance fields"});
                lumNote.after(node("label", {class:"ew-toggle"},
                    clearHdr, "Clear all optional luminance fields"));
                clearHdr.addEventListener("change", () => {
                    for (const name of ["max_luminance_cd_m2","max_frame_avg_luminance_cd_m2",
                        "min_luminance_cd_m2","luminance_codes"]) {
                        parts[name].el.hidden = clearHdr.checked;
                        if (!clearHdr.checked && name !== "luminance_codes") {
                            parts[name].control.disabled = false;
                        }
                    }
                    for (const flagName of ["clear_max_luminance","clear_max_frame_avg_luminance","clear_min_luminance"]) {
                        const cb = hdrClears[flagName];
                        const wrap = hdrClearWraps[flagName];
                        if (!cb || !wrap) continue;
                        if (clearHdr.checked) {
                            cb.checked = false;
                            cb.disabled = true;
                            wrap.hidden = true;
                        } else {
                            cb.disabled = false;
                            wrap.hidden = false;
                        }
                    }
                });
            }
            if (parts.luminance_codes) {
                el.append(cruDetails("Numeric luminance codes (0–255)", parts.luminance_codes.el));
            }
        }
        if (operation === "set_colorimetry" && parts.allow_unassigned) {
            const allow = parts.allow_unassigned;
            const absent = ["md1","md2","md3"].filter(name => !current[name]);
            if (fixed.record_index == null) {
                parts.xvycc601.el.before(button("Use CRU colorimetry defaults", () => {
                    allow.control.value = "";
                    allow.control.dispatchEvent(new Event("change"));
                    for (const [name, part] of Object.entries(parts)) {
                        if (name === "record_index" || name === "allow_unassigned") continue;
                        part.control.value = String(["xvycc601","xvycc709","md0"].includes(name));
                    }
                    el.dispatchEvent(new Event("change", {bubbles:true}));
                }));
            }
            allow.control.addEventListener("change", () => {
                const fields = [];
                for (const name of absent) {
                    parts[name]?.el.remove();
                    delete parts[name];
                    if (allow.control.value !== "true") continue;
                    parts[name] = generator(name, spec.params[name], ctx);
                    fields.push(parts[name].el);
                }
                allow.el.after(...fields);
            });
        }
        if (operation === "add_audio_format" || operation === "set_audio_format") audioControls(ctx, parts, el);
        const slot = parts.position || parts.index;
        if (destination && slot) {
            slot.el.append(node("small", {}, "Leave blank to append. Positions start at 1 " +
                "in the chosen list or across lists for Automatic."));
            destination.control.addEventListener("change", () => {
                slot.control.value = "";
                slot.el.hidden = ["new","cru-type-i"].includes(destination.control.value);
            });
        }
        if (operation === "set_localized_strings") el.append(hint("Clear a field to remove its text."));
        else if (operation === "add_localized_table") el.append(hint(
            "Use a language code such as ENG or FRA. Leave language and country blank for a neutral entry."));
        else if (optional) el.append(hint("Only filled fields are sent. An asterisk marks a required value."));
        return {el, read:() => {
            const params = {...fixed, ...destination?.read(), ...readCode?.()};
            for (const [name,part] of Object.entries(parts)) {
                if (part.el.hidden) {
                    if (name === "channels" && operation === "add_audio_format") params.channels = null;
                    continue;
                }
                if (operation === "set_hdmi_latency" && name.endsWith("_supported") && part.control.value === "unknown") {
                    (params.unknown ??= []).push(name.replace(/_supported$/, ""));
                    continue;
                }
                const value = part.read();
                if (value !== undefined) params[name] = value;
            }
            if (operation === "set_vrr_range" && params.min_hz != null && params.max_hz != null) {
                validateHfVrr(params.min_hz, params.max_hz, parts.min_hz.control, parts.max_hz.control);
            }
            if (operation === "add_audio_format") {
                if (!params.sample_rates_khz?.length) {
                    invalid(parts.sample_rates_khz.control, "Sample rates (kHz) is required.");
                }
                if (!parts.bit_depths.el.hidden && !params.bit_depths?.length) {
                    invalid(parts.bit_depths.control, "Bit depths is required for LPCM.");
                }
            }
            if (operation === "set_base_features" && Object.keys(params).length === 0) {
                invalid(parts.gamma?.control || el.querySelector("input, select"), "Enter a value to change before reviewing.");
            }
            if (operation === "set_hdr_static") {
                for (const [flagName, cb] of Object.entries(hdrClears)) {
                    if (clearHdr?.checked && flagName !== "clear_ictcp") continue;
                    if (cb.checked) params[flagName] = true;
                }
                if (params.max_luminance_cd_m2 != null && (params.max_luminance_cd_m2 < 50 || params.max_luminance_cd_m2 > MAX_HDR_LUM)) {
                    invalid(parts.max_luminance_cd_m2.control, "Peak luminance must be between 50 and 12,525.72 cd/m².");
                }
                if (params.max_frame_avg_luminance_cd_m2 != null && (params.max_frame_avg_luminance_cd_m2 < 50 || params.max_frame_avg_luminance_cd_m2 > MAX_HDR_LUM)) {
                    invalid(parts.max_frame_avg_luminance_cd_m2.control, "Frame-average luminance must be between 50 and 12,525.72 cd/m².");
                }
                if (params.min_luminance_cd_m2 != null) {
                    if (params.min_luminance_cd_m2 <= 0) {
                        invalid(parts.min_luminance_cd_m2.control, "Minimum luminance must be positive (up to 1% of the encoded peak).");
                    }
                    const peakCode = params.clear_max_luminance ? 0 : (
                        params.max_luminance_cd_m2 != null
                            ? Math.max(1, Math.min(255, Math.round(32 * Math.log2(params.max_luminance_cd_m2 / 50))))
                            : (Number.isInteger(current?.max_luminance) && current.max_luminance > 0 ? current.max_luminance : 0)
                    );
                    if (!peakCode) {
                        invalid(parts.min_luminance_cd_m2.control, "Minimum luminance requires Peak luminance.");
                    }
                    const refPeak = 50 * Math.pow(2, peakCode / 32);
                    if (params.min_luminance_cd_m2 > refPeak / 100) {
                        invalid(
                            parts.min_luminance_cd_m2.control,
                            "Minimum luminance must be at most " + (refPeak / 100).toPrecision(4) +
                            " cd/m² (1% of the encoded peak " + refPeak.toFixed(2) + " cd/m²)."
                        );
                    }
                }
            }
            if (operation === "set_standard_timings" && !params.timings?.length) delete params.allow_partial_base;
            if (clearHdr?.checked) params.luminance_codes = [];
            return videoSlot(operation) ? videoParams(params) : params;
        }};
    }

    function cruPolarity(timing) {
        // DetailedResolutionClass::Read takes DTD byte 17 bits 1 and 2 as polarity
        // even for analog or composite sync. Write always emits digital separate sync.
        if (timing?.sync_type == null || timing.sync_type === 3) return timing;
        return {...timing, h_sync_positive:timing.h_sync_positive ?? !timing.sync_on_green,
            v_sync_positive:timing.serrated};
    }

    const marginMethods = ["gtf","cvt","cvt-rb"];
    const directFormula = method => marginMethods.includes(method) || method === "cvt-rb2";
    function countsBorders(base, target) {
        return target === "base" && base.edid_version === 1 && base.edid_revision === 4;
    }
    function hasSeparateBorders(t) {
        return t.timing_type == null && (t.h_total > t.h_active + t.h_blanking ||
            t.frame_v_total > t.frame_v_active + t.frame_v_blanking);
    }
    function supportsMargins(base, target, method) {
        return countsBorders(base, target) && marginMethods.includes(method);
    }

    function timingForm(ctx) {
        const {fixed, catalog, timing: destination, copiedTiming, ext} = ctx;
        // Copy the signal. The selected slot determines clock precision and metadata.
        const cru = ctx.pasteFlags === "cru";
        const t = cru ? cruPolarity(copiedTiming) : copiedTiming ?? destination;
        const did = fixed.target === "displayid";
        const replace = fixed.replace_index != null;
        const type7 = did && (replace ? destination.timing_type === 7 : ext?.decoded?.version_major === 2);
        const sameType = (t?.timing_type ?? 0) === (did ? type7 ? 7 : 1 : 0);
        // The dialog can copy an unsaved calculation with no source slot. Its
        // totals identify the border convention even after loading another EDID.
        if (ctx.pasteFlags === true && (t.h_border || t.v_border) &&
                hasSeparateBorders(t) !== countsBorders(ctx.doc.base, fixed.target))
            throw new Error("Pasting these borders here would change the totals and refresh rate. " +
                "Choose Paste with CRU metadata to review the conversion.");
        if (cru && t.interlaced && !sameType) {
            const height = t.frame_v_active ?? t.v_active;
            const sync = t.frame_v_sync_width ?? t.v_sync_width;
            const blank = t.frame_v_blanking ?? t.v_blank;
            if (height % 2 || sync % 2 || blank % 2 !== 1)
                throw new Error("CRU requires even active lines and sync width and odd vertical blanking to change interlaced formats.");
            if (!did && t.v_front_porch < 2)
                throw new Error("This interlaced front porch would be zero lines per field in an EDID descriptor.");
        }
        const manual = ["manual", "manual-vtotal"];
        const defaultCalcMethod = Object.hasOwn(catalog.timing_methods || {}, "auto") ? "auto" : "cvt-rb2";
        const method = groupedMethodSelect(catalog.timing_methods, t ? "manual" : defaultCalcMethod);
        method.dataset.field="method";
        attachTooltip(method, "method", "program_timing");
        const scan = choices([["p","Progressive"],["i","Interlaced"]], t?.interlaced ? "i" : "p");
        scan.dataset.field="scan";
        attachTooltip(scan, "interlaced", "program_timing");
        // Paste keeps the receiving dialog's rate source and reinitializes
        // its frequencies at the destination's clock precision.
        const editRate = (t?.timing_type === 7) === type7 ? t?.edit_refresh_hz : t?.other_step_refresh_hz;
        const rateSource = choices([
            ["refresh_hz","Vertical rate (Hz)"], ["pixel_clock_khz","Pixel clock (kHz)"],
            ["h_rate_khz","Horizontal rate (kHz)"],
        ], ctx.rateDriver ?? (t && editRate == null ? "pixel_clock_khz" : "refresh_hz"));
        const input = (name, label, value, integer = true) => {
            const control = node("input", {type:"text", inputMode:integer ? "numeric" : "decimal",
                value:value ?? "", autocomplete:"off", spellcheck:false});
            control.dataset.field = name;
            return {control, el:labelled(label,control,tooltipKeyFor(name, "program_timing")), read:() => numeric(control,integer,label)};
        };
        const w = input("width","Width (pixels)",t?.h_active);
        const h = input("height","Height (lines)",t?.frame_v_active ?? t?.v_active);
        // CRU DetailedResolutionClass::Paste rounds a copied clock up to the destination tick.
        const clock = copiedTiming && !type7 ? Math.ceil(t.pixel_clock_khz / 10) * 10 : t?.pixel_clock_khz;
        const rates = {
            refresh_hz: input("refresh_hz","Vertical rate (Hz)",
                editRate ?? (t ? rateInput(t.refresh_rate) : ""),false),
            pixel_clock_khz: input("pixel_clock_khz",labelOf("pixel_clock_khz"),clock),
            h_rate_khz: input("h_rate_khz","Horizontal rate (kHz)",
                t ? Math.floor(clock * 1000 / (t.h_active + (t.h_blanking ?? t.h_blank))) / 1000 : "",false),
        };
        const ratesLabel = labelled("Calculate from", rateSource);
        const clockMode = choices([["keep","Keep entered pixel clock"],["adjust","Trim clock to target refresh"]]);
        clockMode.dataset.field = "adjust_pixel_clock";
        const clockModeLabel = labelled("After calculating vertical total", clockMode);
        const reduced = node("input", {type:"checkbox"});
        const optimized = node("label",{class:"ew-toggle"}, reduced, "Use 1000/1001 video rate");
        const margins = node("input", {type:"checkbox"});
        margins.dataset.field = "margins";
        const marginLabel = node("label",{class:"ew-toggle"}, margins, "Calculate 1.8% borders on each side");
        const convertDestination = cru && replace && destination.sync_type != null && destination.sync_type !== 3;
        const initialSync = convertDestination ? cruPolarity(destination) : t?.cru_start ? t : null;
        const polarityDefault = t?.cru_start ? "Use starting sync polarity" :
            convertDestination ? "Use original CRU sync bits" :
            replace && destination.h_sync_positive != null && destination.v_sync_positive != null
                ? "Keep existing sync polarity" : "Default (+H / −V)";
        const exactSync = choices([["",polarityDefault],["++","+H / +V"],["+-","+H / −V"],["-+","−H / +V"],["--","−H / −V"]],"");
        const exactLabel = labelled("Sync polarity",exactSync);
        // DisplayID stores full frames. CRU rounds an odd interlaced front
        // porch down to whole lines per field only when pasting into a DTD.
        // Never make a zero porch or silently fix a different parity error.
        const alignFront = !did && copiedTiming?.interlaced && t.timing_type != null &&
            t.v_active % 2 === 0 && t.v_sync_width % 2 === 0 && t.v_blank % 2 === 1 &&
            t.v_front_porch > 1 && t.v_front_porch % 2 === 1;
        const axes = ["h","v"].map((axis,i) => {
            const count = i ? h : w;
            const pre = t?.[axis+"_front_porch"];
            let front = i ? t?.frame_v_front_porch ?? pre : pre;
            if (i && alignFront) front -= 1;
            const length = t?.[axis+"_sync_width"];
            const sync = i ? t?.frame_v_sync_width ?? length : length;
            const rawBlank = t?.[axis+"_blanking"] ?? t?.[axis+"_blank"];
            const blank = i ? t?.frame_v_blanking ?? rawBlank : rawBlank;
            const f = input(axis+"_front_porch","Front porch",front);
            const s = input(axis+"_sync_width","Sync width",sync);
            const polarity = t?.[axis+"_sync_positive"];
            const sign = choices([["","Choose…"],["+","Positive"],["-","Negative"]],
                polarity == null ? "" : polarity ? "+" : "-");
            sign.dataset.field=axis+"_sync_positive";
            attachTooltip(sign, axis+"_sync_polarity");
            const unit = choices([["total","Total"],["blanking","Blanking"],["back_porch","Back porch"]],
                ctx.constraints?.units[i] ?? "back_porch");
            unit.dataset.field=axis+"_constraint";
            const amount = input(axis+"_"+unit.value, unit.selectedOptions[0].text,
                t ? blank + axisOffset(unit.value, Number(count.control.value), front, sync) : null);
            const labelUnit = () => {
                amount.el.querySelector("span").textContent = unit.selectedOptions[0].text;
                amount.control.setAttribute("aria-label",unit.selectedOptions[0].text);
                amount.control.dataset.field = axis+"_"+unit.value;
            };
            const unitLabel = labelled("Specify",unit);
            const el = node("fieldset",{class:"ew-axis"},
                node("legend",{},i ? "Vertical · lines" : "Horizontal · pixels"),
                f.el,s.el,labelled("Sync polarity",sign),unitLabel,amount.el);
            return {el, axis, front:f.control, sync:s.control, sign, style:unit, size:amount.control, labelUnit,
                update:solve => {
                    amount.el.hidden = unitLabel.hidden = Boolean(i && solve);
                },
                read:(params,solve) => {
                    params[axis+"_front_porch"] = f.read();
                    params[axis+"_sync_width"] = s.read();
                    if (!sign.value) invalid(sign,"Choose the " + (i ? "vertical" : "horizontal") + " sync polarity.");
                    params[axis+"_sync_positive"] = sign.value === "+";
                    if (!(i && solve)) params[axis+"_"+unit.value] = amount.read();
                },
            };
        });
        const linked = node("input",{type:"checkbox",checked:ctx.constraints?.linked ?? false});
        linked.dataset.field = "link_constraints";
        const linkLabel = node("label",{class:"ew-toggle"},linked,"Link axis constraints");
        timingUnits(axes,w.control,h.control,linked,method);
        const fieldLines = node("input",{type:"checkbox"});
        fieldLines.dataset.field = "field_lines";
        const fieldLabel = node("label",{class:"ew-toggle"},fieldLines,"Lines per field");
        const geometry = node("div",{class:"ew-axes"},...axes.map(x=>x.el));
        const probe = timingProbe();
        const fields = node("div",{class:"ew-fields"},labelled("Calculation",method,"method"),labelled("Scan",scan,"interlaced"),
            w.el,h.el,fieldLabel,ratesLabel,...Object.values(rates).map(v => v.el),clockModeLabel,exactLabel,optimized,marginLabel,
            probe.el,linkLabel,geometry);
        const list = did ? listDestination(ctx) : null;
        if (list) fields.prepend(list.el);
        const extras = {};
        const revision = destination?.revision & 7;
        const identifiers = did ? ["preferred","ycbcr420"] : cru ? [] : ["h_image_size_mm","v_image_size_mm"];
        for (const name of identifiers) {
            if (did && name === "ycbcr420" && (!type7 || replace && revision<2)) continue;
            if (did && name === "preferred" && replace && revision>=2) continue;
            const copyPreference = ctx.pasteFlags && name === "preferred" &&
                (copiedTiming.timing_type == null ? cru : (copiedTiming.revision & 7) < 2);
            const part = generator(name, catalog.operations.program_timing.params[name],ctx,
                copyPreference ? Boolean(copiedTiming.preferred) : destination?.[name]);
            if (did && !replace) part.control.options[0].text = "Default · No";
            if (!did && !replace) part.control.placeholder = "From this display";
            fields.append(part.el);
            extras[name] = part;
        }
        const mutualExclusionNote = did && type7 && extras.preferred && extras.ycbcr420 ?
            hint("Preferred (revision 0) and YCbCr 4:2:0 (revision 2) cannot both be enabled on the same DisplayID Type VII timing.") : null;
        if (mutualExclusionNote) {
            extras.ycbcr420.el.after(mutualExclusionNote);
            extras.preferred.control.addEventListener("change", () => {
                if (extras.preferred.control.value === "true" && extras.ycbcr420.control.value === "true") {
                    extras.ycbcr420.control.value = "false";
                }
            });
            extras.ycbcr420.control.addEventListener("change", () => {
                if (extras.ycbcr420.control.value === "true" && extras.preferred.control.value === "true") {
                    extras.preferred.control.value = "false";
                }
            });
        }
        if (destination?.sync_type != null && destination.sync_type !== 3) {
            fields.prepend(hint("This timing currently uses composite sync (sync type " + destination.sync_type +
                "). Saving from the calculator writes digital separate sync. Use the record byte editor to keep composite sync."));
        }
        if (copiedTiming) {
            fields.prepend(hint(cru ?
                (t.cru_start ? "CRU 1.5.3 starts with borders and stereo cleared. " :
                    "CRU 1.5.3 paste. Stereo transfers between matching timing types. Mono clears stereo. ") +
                (did ? "Picture aspect becomes 1:1. Preference is separate from the destination’s 4:2:0 flag." :
                    "Image size in mm becomes one quarter of the active pixels and lines per field, rounded down.") :
                ctx.pasteFlags ?
                "A dialog paste uses the copied signal and compatible borders, stereo, picture aspect and preference. Check the destination’s image size and color flags." :
                replace ?
                "Review the copied timing and sync polarity. The selected slot keeps its display settings and references." :
                "This creates a new timing from the copied geometry. Check sync and image size. Source flags, borders, stereo and optional bytes are not copied."));
            if (t.cru_start) fields.prepend(hint(
                "CRU starting timing · " + (t.startLabel ?? "Base EDID") +
                ". Review the calculated signal. This is not evidence of display support."));
            if (convertDestination || t !== copiedTiming) fields.prepend(hint(
                "Compatibility paste converts composite sync to digital separate sync. Check both polarities before applying. " +
                "Use the record byte editor to keep composite sync."));
            if (alignFront) fields.prepend(hint(
                "Paste rounded the vertical front porch from "+t.v_front_porch+" to "+(t.v_front_porch-1)+
                " lines per frame to fit whole lines per field. The vertical total stays the same."));
            if (clock !== t.pixel_clock_khz) fields.prepend(hint(
                "The copied "+t.pixel_clock_khz+" kHz clock rounds up to "+clock+" kHz in this format’s 10 kHz steps."));
        }
        const info = hint("");
        const update = () => {
            const solve = method.value === "manual-vtotal";
            const direct = method.value === "manual" || method.value === "gtf";
            const source = direct ? rateSource.value : "refresh_hz";
            if (did && !replace) {
                const index = fixed.record_index ?? list?.read().record_index;
                const flags = index == null ? null : ext.records[index].revision & 7;
                if (extras.preferred) extras.preferred.el.hidden = flags != null && flags >= 2;
                if (extras.ycbcr420) extras.ycbcr420.el.hidden = flags != null && flags < 2;
            }
            ratesLabel.hidden = !direct;
            clockModeLabel.hidden = !solve;
            geometry.hidden = linkLabel.hidden = !manual.includes(method.value);
            fieldLabel.hidden = did || scan.value !== "i" || geometry.hidden;
            const title = fieldLines.checked ? "Field height (lines per field)" :
                scan.value === "i" ? "Height (lines, full frame)" : "Height (lines)";
            h.el.querySelector("span").textContent = title;
            h.control.setAttribute("aria-label",title);
            axes[1].el.querySelector("legend").textContent = fieldLines.checked ? "Vertical · lines (per field)" :
                scan.value === "i" ? "Vertical · lines (full frame)" : "Vertical · lines";
            optimized.hidden = method.value !== "cvt-rb2";
            marginLabel.hidden = !supportsMargins(ctx.doc.base, fixed.target, method.value);
            exactLabel.hidden = !["exact","exact-reduced"].includes(method.value);
            axes.forEach(part => part.update(solve));
            for (const [key, column] of Object.entries(rates))
                column.el.hidden = key !== source && !(solve && key === "pixel_clock_khz");
            info.textContent = (fieldLines.checked ?
                "Enter lines per field and the field rate. Review shows full frames including one extra blanking line. " :
                scan.value === "i" ? "Enter full-frame vertical counts and the field rate. " : "") +
                (!fieldLabel.hidden && !fieldLines.checked ?
                    "Use even vertical front porch and sync counts, and an odd vertical total. " : "") +
                (solve ? "The pixel clock and vertical rate determine the vertical total. " : "") +
                "Clock steps are " + (type7 ? "1" : "10") +
                " kHz. Review the encoded timing before accepting.";
            liveSummary?.update();
        };
        const liveSummary = liveTimingSummary(() => {
            const ha = Number(w.control.value);
            const va = Number(h.control.value);
            const isI = scan.value === "i";
            const clk = Number(rates.pixel_clock_khz.control.value);
            const readAxis = a => {
                const f = Number(a.front.value), s = Number(a.sync.value), sz = Number(a.size.value);
                const active = a.axis === "v" ? va : ha;
                const blank = Number.isFinite(sz) ? sz - axisOffset(a.style.value, active, f, s) : NaN;
                return {f, s, blank};
            };
            const hx = readAxis(axes[0]), vx = readAxis(axes[1]);
            return {
                hActive: ha, vActive: va, interlaced: fieldLines.checked ? true : isI,
                clockKhz: manual.includes(method.value) ? clk : NaN,
                hBlank: manual.includes(method.value) ? hx.blank : NaN,
                vBlank: method.value === "manual" ? vx.blank : NaN,
                hFront: hx.f, hSync: hx.s, vFront: vx.f, vSync: vx.s,
            };
        });
        const lineUnits = timingLineUnits(fieldLines,h.control,axes[1],method,update);
        if (ctx.constraints?.fieldLines && !did && scan.value === "i" && !lineUnits.set(true))
            throw new Error("This timing cannot be expressed as whole lines per field.");
        list?.control.addEventListener("change",update);
        fields.append(info, liveSummary.el);
        for (const el of [w.control, h.control, rates.pixel_clock_khz.control, ...axes.flatMap(a => [a.front, a.sync, a.size, a.style])]) {
            el.addEventListener("input", liveSummary.update);
            el.addEventListener("change", liveSummary.update);
        }
        update();
        const scanNotice = node("p", {class:"ew-wide workspace-warning", role:"status", hidden:true});
        h.el.after(scanNotice);
        const transition = timingTransition({
            method, driver:rateSource, clockMode, width:w.control, height:h.control, scan, axes, update,
            scanNotice, lineUnits, probe, target:() => fixed.target,
            rates:Object.fromEntries(Object.entries(rates).map(([key, field])=>[key, field.control])),
            initial:copiedTiming ? {
                ...t, pixel_clock_khz:clock, edit_refresh_hz:editRate,
                v_front_porch:alignFront ? t.v_front_porch - 1 : t.v_front_porch,
            } : t,
            dependencies:[reduced, exactSync, margins],
        });
        const lockTiming = flag => { method.disabled = rateSource.disabled = scan.disabled = probe.trigger.disabled = flag; };
        const timingConstraints = () => ({linked:linked.checked, fieldLines:fieldLines.checked, units:axes.map(a => a.style.value)});
        return {el:fields, transition, probe, lockTiming, rateSource, timingConstraints, read:() => {
            const params = {...fixed,...list?.read(),method:method.value,
                width:w.read(),height:h.read(),interlaced:scan.value==="i"};
            const solve = method.value === "manual-vtotal";
            const source = transition.rateSource();
            if (source === "refresh_hz") params.refresh_hz = rates.refresh_hz.read();
            else if (method.value === "gtf") params[source] = rates[source].read();
            if (manual.includes(method.value)) {
                params.manual = {};
                axes.forEach(axis => axis.read(params.manual,solve));
                lineUnits.collect(params);
                if (source !== "refresh_hz") params.manual[source] = rates[source].read();
                if (solve) {
                    params.manual.pixel_clock_khz = rates.pixel_clock_khz.read();
                    params.manual.adjust_pixel_clock = clockMode.value === "adjust";
                }
            }
            if (!exactLabel.hidden && exactSync.value) params.polarity = [...exactSync.value].map(v=>v==="+");
            else if (!exactLabel.hidden && initialSync)
                params.polarity = [initialSync.h_sync_positive, initialSync.v_sync_positive];
            if (!optimized.hidden && reduced.checked) params.video_optimized = true;
            if (ctx.pasteFlags) {
                // Both DisplayID families share the stereo encoding. Base EDID
                // codes 0 and 1 denote mono. Other codes cannot cross formats.
                const fromDid = t.timing_type != null;
                const sourceStereo = t.stereo_mode ?? t.stereo;
                const name = did ? "stereo" : "stereo_mode";
                const mono = fromDid ? sourceStereo === 0 : sourceStereo < 2;
                if (cru) {
                    // DetailedResolutionClass::Paste and its descriptor writer.
                    if (mono) params[name] = 0;
                    else if (sameType) params[name] = sourceStereo;
                    if (did) params.aspect_code = 0;
                    else params.cru_image_size = true;
                } else {
                    if (fromDid && did && params.width === t.h_active && params.height === t.v_active)
                        params.aspect_code = t.aspect_code;
                    if (fromDid === did) params[name] = sourceStereo;
                    else if (mono) params[name] = 0;
                }
                // Pasted borders belong to the copied signal. A new VESA formula sets its own.
                if (!did && !directFormula(params.method)) {
                    params.h_border = t.h_border ?? 0;
                    params.v_border = t.v_border ?? 0;
                }
            }
            for (const [name,part] of Object.entries(extras)) {
                if (part.el.hidden) continue;
                const value = part.read();
                if (value !== undefined) params[name] = value;
            }
            if (params.preferred === true && params.ycbcr420 === true) {
                invalid(extras.ycbcr420.control, "Choose either Preferred or YCbCr 4:2:0, not both.");
            }
            transition.applyBorders(params, !marginLabel.hidden && margins.checked);
            return params;
        }};
    }

    // Rate inputs round up to the next clock tick. Rounding the displayed rate
    // up as well can add a tick or shorten a calculated vertical total.
    const rateInput = value => Math.floor(value * 1e8) / 1e8;
    function axisOffset(unit, active, front, sync) {
        return unit === "total" ? active : unit === "back_porch" ? -front - sync : 0;
    }

    // CRU stores two fields per frame with one implicit extra blanking line.
    // Only the displayed units change. Reviews and saved plans use frame counts.
    function timingLineUnits(toggle, height, vertical, method, update) {
        const controls = [height, vertical.front, vertical.sync, vertical.size];
        let active = false;
        const expand = (value, control) => 2 * value + (control === vertical.size ? 1 : 0);
        function set(enabled, mode = method.value, fromFrames = false) {
            if (fromFrames) active = toggle.checked = false;
            if (enabled === active) return true;
            const changes = [];
            for (const el of controls) {
                if (el === vertical.size && mode === "manual-vtotal") {
                    changes.push([el, ""]);
                    continue;
                }
                const text = el.value.trim();
                if (!text && !el.validity.badInput) continue;
                const n = /^\d+$/.test(text) ? Number(text) : NaN;
                const lines = enabled ? (n - (el === vertical.size ? 1 : 0)) / 2 : expand(n, el);
                if (!Number.isSafeInteger(n) || !Number.isSafeInteger(lines) || lines < 0) {
                    toggle.checked = active;
                    el.setCustomValidity(enabled ?
                        "Use even height, front porch and sync width, and odd back porch, blanking or total." :
                        "Enter a whole, nonnegative line count.");
                    el.reportValidity();
                    el.setCustomValidity("");
                    return false;
                }
                changes.push([el, lines]);
            }
            for (const [el, value] of changes) el.value = value;
            active = toggle.checked = enabled;
            return true;
        }
        toggle.addEventListener("change", () => { set(toggle.checked); update(); });
        return {
            set,
            frameValue(el) {
                return active && controls.includes(el) && el.value.trim() ? String(expand(Number(el.value), el)) : el.value;
            },
            refill(mode, allowed) { set(active && allowed, mode, true); },
            collect(params) {
                if (!active) return;
                const m = params.manual;
                if (!params.interlaced || params.target === "displayid" || !m)
                    throw new Error("Field counts require an interlaced EDID descriptor.");
                const frame = (value, el) => {
                    const lines = expand(value, el);
                    if (value < 0 || !Number.isSafeInteger(lines)) invalid(el, "Enter a whole, nonnegative line count.");
                    return lines;
                };
                params.height = frame(params.height, height);
                m.v_front_porch = frame(m.v_front_porch, vertical.front);
                m.v_sync_width = frame(m.v_sync_width, vertical.sync);
                const key = "v_" + vertical.style.value;
                if (key in m) m[key] = frame(m[key], vertical.size);
            },
        };
    }

    // CRU shares one back porch / blanking / total choice across both axes.
    // Convert both amounts before changing either so a partial edit cannot lose geometry.
    function timingUnits(axes, width, height, linked, method) {
        const previous = new Map(axes.map(a => [a, a.style.value]));
        const read = el => /^\d+$/.test(el.value.trim()) ? Number(el.value) : NaN;
        function convert(source) {
            const next = source.style.value;
            const changes = [];
            for (const a of linked.checked ? axes : [source]) {
                const unit = previous.get(a);
                if (unit === next) continue;
                const {size, front, sync} = a;
                const vertical = a.axis === "v";
                let value = "";
                // QFT solves the vertical total and refills it on return to Manual.
                if (!(vertical && method.value === "manual-vtotal") && (size.value.trim() || size.validity.badInput)) {
                    const offset = key => axisOffset(key, read(vertical ? height : width), read(front), read(sync));
                    value = read(size) - offset(unit) + offset(next);
                    if (!Number.isSafeInteger(value) || value < 0) {
                        source.style.value = previous.get(source);
                        size.setCustomValidity("Complete the dimensions and porches before changing this unit.");
                        size.reportValidity();
                        size.setCustomValidity("");
                        return false;
                    }
                }
                changes.push([a, value]);
            }
            for (const [a, value] of changes) {
                a.size.value = String(value);
                a.style.value = next;
                previous.set(a, next);
                a.labelUnit();
            }
            return true;
        }
        for (const a of axes) a.style.addEventListener("change", () => convert(a));
        linked.addEventListener("change", () => {
            if (linked.checked && !convert(axes[0])) linked.checked = false;
        });
    }

    function encodedTiming(candidate, index, params) {
        const ext = index && candidate.extensions.find(item=>item.index===index);
        const row = params.create && ext?.tag === 112 ? ext.records.length - 1 : params.record_index;
        const section = index ? ext?.decoded : candidate.base;
        const all = section?.timings ?? section?.detailed_timings;
        const list = row == null ? all : all?.filter(t=>t.record_index === row);
        return list?.[params.replace_index ?? params.index ?? params.position ?? list.length-1];
    }

    // Show the same signal before and after packing. CRU's actual frequencies
    // truncate to three decimals. The pixel clock remains exact in kHz.
    function timingReadout(t, method) {
        const axis = (active, front, sync, blank) => [active,front,sync,blank-front-sync,blank,active+blank];
        const h = axis(t.h_active,t.h_front_porch,t.h_sync_width,t.h_blanking ?? t.h_blank);
        const v = axis(t.frame_v_active ?? t.v_active,t.frame_v_front_porch ?? t.v_front_porch,
            t.frame_v_sync_width ?? t.v_sync_width,t.frame_v_blanking ?? t.v_blanking ?? t.v_blank);
        const fields = t.interlaced && t.timing_type == null &&
            v[0] % 2 === 0 && v[1] % 2 === 0 && v[2] % 2 === 0 && v[4] % 2 === 1;
        const clock = t.pixel_clock_khz;
        const rate = (scale, total) => total > 0 ? (Math.floor(clock * scale / total) / 1000).toFixed(3) : "—";
        const separate = hasSeparateBorders(t);
        const pixels = h[5]*v[5];
        const vertical = (factor, label) => {
            const cru = rate(1e6*factor,pixels);
            const display = cru + " Hz" + label;
            if (pixels <= 0) return display;
            const actual = Number((clock*1000*factor/pixels).toFixed(5));
            return actual === Number(cru) ? display : display + " (CRU) · " + actual + " Hz" + label + " calculated";
        };
        const scan = t.interlaced ? "i · " + vertical(2," field rate") + " · " + vertical(1," frame rate") :
            "p · " + vertical(1,"");
        const header = ["Parameter","Horizontal (pixels)","Vertical (lines per frame)"];
        if (fields) header.push("Lines per field");
        const rows = ["Active","Front porch","Sync width","Back porch","Blanking","Total"].map((label,i) =>
            node("tr",{},node("th",{scope:"row"},label),node("td",{},h[i]),node("td",{},v[i]),
                fields ? node("td",{},Math.floor(v[i]/2)) : null));
        const polarity = (name, sign) => sign == null ? "" : " · " + (sign ? "+" : "−") + name;
        return node("div",{class:"ew-signal"},
            node("strong",{},h[0]+" × "+v[0]+scan),
            t.interlaced && method === "cvt-rb2" ? hint(
                "Interlaced CVT-RB2 uses the legacy calculation for compatibility only. " +
                "CVT 2.0 and 2.1 require progressive scan for RB2.") : null,
            separate ? hint("EDID 1.4 includes borders of " + t.h_border + " pixels per side and " +
                t.v_border + " lines per edge" + (t.interlaced ? " per field" : "") + ". Wire totals are " +
                t.h_total + " × " + t.frame_v_total + " at " + Number(t.refresh_rate.toFixed(5)) +
                " Hz. The CRU and Linux counts below exclude these borders.") : null,
            node("p",{},clock+" kHz pixel clock ("+(clock/1000).toFixed(3)+" MHz) · "+
                rate(1000,h[5])+" kHz horizontal"),
            node("p",{},h[5]+" × "+v[5]+" total"+polarity("H",t.h_sync_positive)+polarity("V",t.v_sync_positive)),
            node("table",{"aria-label":"Timing geometry"},
                node("thead",{},node("tr",{},...header.map(label=>node("th",{scope:"col"},label)))),
                node("tbody",{},...rows)),
            fields ? hint("A frame includes two fields and one extra blanking line.") : null);
    }

    function timingProbe() {
        const trigger = node("button",{type:"button",class:"ew-button"},"Calculate timing");
        const output = node("div",{hidden:true,role:"region","aria-label":"Calculated timing","aria-live":"polite"});
        const el = node("div",{class:"ew-wide ew-calculation"},trigger,output);
        let revision = 0;
        function clear() {
            revision++;
            output.hidden = true;
            output.replaceChildren();
        }
        return {el,trigger,clear,async calculate(operation, check, baseline) {
            clear();
            const ticket = revision;
            const timing = await calculateTiming(operation, baseline);
            return () => {
                check();
                if (revision !== ticket || !el.isConnected) throw new Error("The timing changed. Calculate it again.");
                output.replaceChildren(timingReadout(timing, operation.params.method),
                    hint("Calculation only. Review changes checks whether the timing fits the chosen slot."));
                output.hidden = false;
                el.scrollIntoView({block:"nearest"});
            };
        }};
    }

    // Keep intermediate calculations independent of source slot capacity. Only
    // Review changes packs the destination and produces a commit-ready review.
    async function calculateTiming(operation, baseline) {
        const {timing} = await shell.workspace.request("/api/timing-preview", {
            method:"POST", body:JSON.stringify({edid_hex:baseline, operation}),
        });
        if (!Number.isSafeInteger(timing?.pixel_clock_khz) || !Number.isFinite(timing.refresh_rate))
            throw new Error("The timing calculation returned an incomplete signal.");
        return timing;
    }

    // CRU DetailedResolutionClass::UpdateInterlaced treats odd or very wide
    // progressive DTDs as field-sized. DisplayID always uses frame dimensions.
    function interlacedHeight(target, width, height) {
        if (!["base", "cta", "vtb"].includes(target) || !Number.isSafeInteger(height) || height <= 0) return height;
        const wide = width >= 2 * height && height !== 480 && height !== 576;
        return height % 2 || wide ? 2 * height : height;
    }

    function scanParameters(p, t, interlaced, nextHeight, paired) {
        const manual = p.manual;
        const geometry = paired ?? t;
        const height = geometry.frame_v_active ?? geometry.v_active;
        let front = geometry.frame_v_front_porch ?? geometry.v_front_porch;
        let sync = geometry.frame_v_sync_width ?? geometry.v_sync_width;
        let back = (geometry.frame_v_blanking ?? geometry.v_blank) - front - sync;
        if (paired) {
            // A frequency change leaves the opposite scan's porches intact, even in QFT.
            nextHeight = height;
        } else if (height === 1080 && front === 4 && sync === (interlaced ? 5 : 10) && back === (interlaced ? 36 : 31)) {
            // This exact 1080-line porch pattern takes precedence over the width rule.
            nextHeight = height;
            sync = interlaced ? 10 : 5;
            back = interlaced ? 31 : 36;
        } else if (interlaced) {
            front *= 2;
            sync *= 2;
            back = back * 2 + 1;
        } else {
            if (front % 2 || sync % 2 || back % 2 !== 1)
                throw new Error("These full-frame porches and sync cannot be halved without losing lines.");
            front /= 2;
            sync /= 2;
            back = (back - 1) / 2;
        }
        p.interlaced = interlaced;
        p.height = nextHeight;
        if (!manual) return;
        manual.v_front_porch = front;
        manual.v_sync_width = sync;
        if ("v_total" in manual) manual.v_total = nextHeight + front + sync + back;
        if ("v_blanking" in manual) manual.v_blanking = front + sync + back;
        if ("v_back_porch" in manual) manual.v_back_porch = back;
    }

    // Read the previous calculation before switching its inputs. The caller
    // checks that the form and document still match before accepting a result.
    function timingTransition({method, driver, clockMode, width, height, scan, scanNotice, target, rates, axes, lineUnits, probe, update,
                               initial = null, dependencies = []}) {
        const readScan = () => scan.type === "checkbox" ? scan.checked : scan.value === "i";
        const setScan = value => {
            if (scan.type === "checkbox") scan.checked = value;
            else scan.value = value ? "i" : "p";
        };
        let mode = method.value, source = driver.value, current = initial, carried = null;
        let started = Boolean(initial), interlaced = readScan(), alternate = null;
        const rb2 = method.querySelector('option[value="cvt-rb2"]');
        const progressiveLabel = rb2 ? rb2.text : "";
        const labelScan = () => {
            if (rb2) rb2.text = interlaced ? "CVT-RB2 (interlaced compatibility only)" : progressiveLabel;
        };
        labelScan();
        // A geometry edit rebuilds the progressive timing from the full interlaced height.
        let doubledFrom = null;
        // CRU uses one frequency choice across manual and QFT. A horizontal
        // source keeps the clock in QFT until a different choice is made.
        const syncClockMode = () => {
            clockMode.value = source === "refresh_hz" ? "adjust" : "keep";
        };
        syncClockMode();
        clockMode.addEventListener("change", () => {
            driver.value = source = clockMode.value === "adjust" ? "refresh_hz" : "pixel_clock_khz";
        });
        const frequencies = Object.values(rates);
        const dimensions = [width, height, ...axes.flatMap(a => [a.front, a.sync, a.size])];
        const controls = [...dimensions, clockMode, ...frequencies, ...dependencies];
        // CRU updates the opposite scan's geometry and frequency separately.
        // Keep the exact clock only for a round trip with no signal edits.
        const pairedGeometry = () => alternate && {height:alternate.height, signal:alternate.signal};
        for (const control of controls) control.addEventListener("input", () => {
            current = null;
            if (frequencies.includes(control) || control === clockMode) alternate = pairedGeometry();
            else if (dimensions.includes(control) && interlaced === readScan() &&
                     alternate?.activeRate === rates.refresh_hz.value) {
                alternate = {rate:alternate.rate, activeRate:alternate.activeRate};
            } else alternate = null;
            if (control === height || interlaced !== readScan()) doubledFrom = null;
            if (control === height || control === width) {
                scanNotice.hidden = true;
                scanNotice.textContent = "";
            }
            if (interlaced !== readScan()) {
                interlaced = readScan();
                labelScan();
            }
        });
        const vertical = axes[1];
        const swapped = [vertical.front, vertical.sync, vertical.size, ...frequencies];
        const offset = unit => axisOffset(unit, Number(height.value), vertical.front.value, vertical.sync.value);
        const capture = () => ({current, signal:current, height:lineUnits.frameValue(height), rate:rates.refresh_hz.value,
            unit:vertical.style.value, values:swapped.map(lineUnits.frameValue)});

        const transition = event => {
            if (event.target === probe.trigger) return probe.calculate;
            const switching = event.target === scan;
            if (!switching && event.target !== method && event.target !== driver) return;
            if (switching) carried = null;
            let next = method.value;
            const selected = driver.value, requested = readScan();
            if (next === mode && selected === source && requested === interlaced) return;
            const lines = Number(lineUnits.frameValue(height));
            const nextHeight = alternate?.height ? Number(alternate.height) :
                switching && requested ? interlacedHeight(target(), Number(width.value), lines) : lines;
            if (switching && requested && nextHeight % 2 === 1) {
                setScan(interlaced);
                throw new Error("Interlaced scanning requires an even full-frame height.");
            }
            const direct = mode === "manual", solve = mode === "manual-vtotal";
            const toManual = next === "manual" || next === "manual-vtotal";
            // A wide 1080-line preset also needs its current porches to identify the exception.
            const check1080 = requested && lines === 1080 && nextHeight !== lines;
            // A refresh-only preset hides the GTF driver. Recompute that input from
            // the visible timing on return instead of reusing an old clock or line rate.
            const changeGtfRate = mode === "gtf" && source !== selected ||
                (mode === "gtf" || next === "gtf") && source !== "refresh_hz" && next !== mode;
            const restoreMargins = carried?.request.margins && target() === "base" && marginMethods.includes(next);
            const needsSignal = restoreMargins ? !current : switching ? direct || solve || check1080 :
                direct ? !current && (toManual || source !== "refresh_hz") : toManual || changeGtfRate;
            const previous = switching && capture();
            const nextRate = rate => alternate?.rate ? Number(alternate.rate) :
                requested && rate < 45 ? rate * 2 : rate;
            const finish = (filled = false) => {
                if (filled) lineUnits.refill(next, requested && toManual);
                if (switching) {
                    previous.activeRate = rates.refresh_hz.value;
                    const result = Number(height.value);
                    const retained = !requested && doubledFrom !== null && result === 2 * doubledFrom;
                    const notices = [];
                    if (retained) {
                        notices.push("Progressive scan keeps the doubled full-frame height of " + result +
                            " lines. Set Height to " + doubledFrom + " to restore the previous line count.");
                    } else if (result !== lines) {
                        notices.push("The scan change sets the full-frame height from " + previous.height + " to " +
                            height.value + " lines. Check the resolution before applying.");
                    }
                    scanNotice.hidden = !notices.length;
                    scanNotice.textContent = notices.join(" ");
                    doubledFrom = requested && lines > 0 && result === 2 * lines ? lines : null;
                }
                alternate = switching ? previous : next === mode ? pairedGeometry() : null;
                setScan(interlaced = requested);
                if (switching) labelScan();
                if (restoreMargins && current) {
                    // Return to the requested VESA rates, or the wire rates after a manual edit.
                    const original = current === carried.signal ? carried.request : {};
                    rates.refresh_hz.value = original.refresh_hz ?? rateInput(current.refresh_rate);
                    const total = current.h_total ?? current.h_active + current.h_blanking;
                    rates.h_rate_khz.value = original.h_rate_khz ?? rateInput(current.pixel_clock_khz / total);
                    current = null;
                }
                if (!toManual) carried = null;
                method.value = mode = next;
                driver.value = source = selected;
                syncClockMode();
                update();
            };
            if (switching && alternate?.values) {
                height.value = alternate.height;
                swapped.forEach((el,i)=>{ el.value = alternate.values[i]; });
                if (vertical.size.value && alternate.unit !== vertical.style.value) {
                    const blank = Number(vertical.size.value) - offset(alternate.unit);
                    vertical.size.value = blank + offset(vertical.style.value);
                }
                current = alternate.current;
                return finish(true);
            }
            // Incomplete new rows have no signal to convert yet.
            const required = [width, height, rates[direct || mode === "gtf" ? source : "refresh_hz"]];
            if (solve) required.push(rates.pixel_clock_khz);
            if (direct || solve) for (const a of axes) {
                required.push(a.front, a.sync, a.sign);
                if (!solve || a.axis === "h") required.push(a.size);
            }
            if (!needsSignal || (!started && required.some(el=>!el.value && !el.validity.badInput))) {
                if ((!requested || !toManual) && !lineUnits.set(false, mode)) {
                    setScan(interlaced);
                    method.value = mode;
                    driver.value = source;
                    return;
                }
                if (!restoreMargins && (!direct || next !== "manual")) current = null;
                if (switching && !check1080 && nextHeight !== lines && Number.isSafeInteger(nextHeight))
                    height.value = nextHeight;
                const rate = Number(rates.refresh_hz.value);
                if (switching && !direct && rate > 0) rates.refresh_hz.value = nextRate(rate);
                return finish();
            }
            // Collect the old mode first. Missing placement or invalid inputs must
            // leave that mode selected, without revealing stale manual values.
            setScan(interlaced);
            method.value = mode;
            driver.value = source;
            return async (operation, check, baseline) => {
                if (switching) {
                    const before = current || await calculateTiming(operation, baseline);
                    check();
                    if (direct && current && source !== "pixel_clock_khz") {
                        delete operation.params.manual.pixel_clock_khz;
                        if (source === "refresh_hz") operation.params.refresh_hz = Number(rates.refresh_hz.value);
                        else operation.params.manual.h_rate_khz = Number(rates.h_rate_khz.value);
                    }
                    previous.signal = before;
                    if (operation.params.refresh_hz != null)
                        operation.params.refresh_hz = nextRate(operation.params.refresh_hz);
                    scanParameters(operation.params, before, requested, nextHeight, alternate?.signal);
                }
                const t = await calculateTiming(operation, baseline);
                return () => {
                    const ht = t.h_active + (t.h_blanking ?? t.h_blank);
                    const vt = t.frame_v_active == null ? t.v_active + t.v_blank : t.frame_v_active + t.frame_v_blanking;
                    const p = operation.params;
                    const vesa = directFormula(mode);
                    // Keep zeros too. A replacement or a paste could otherwise restore
                    // the previous borders when switching to Manual or QFT.
                    if (toManual && vesa && p.target !== "displayid")
                        carried = {signal:t, request:p, borders:{h_border:t.h_border, v_border:t.v_border}};
                    width.value = t.h_active;
                    height.value = t.frame_v_active ?? t.v_active;
                    rates.pixel_clock_khz.value = switching && solve ? p.manual.pixel_clock_khz : t.pixel_clock_khz;
                    // CRU retains a requested rate and truncates derived rates to three decimals.
                    // Direct VESA formulas can intentionally encode a different video rate.
                    const holdTarget = switching || next === "manual-vtotal" || (source === "refresh_hz" && !vesa);
                    const actual = Math.floor(t.pixel_clock_khz * (t.interlaced ? 2e6 : 1e6) / (ht * vt)) / 1000;
                    // Manual and QFT solve with the stored active and blank counts. A wire
                    // target here would count EDID 1.4 borders a second time when packing.
                    const separate = toManual && hasSeparateBorders(t);
                    rates.refresh_hz.value = separate && vesa ? t.edit_refresh_hz ?? actual :
                        holdTarget && p.refresh_hz != null ? p.refresh_hz : vesa ? rateInput(t.refresh_rate) : actual;
                    const lineTotal = toManual ? ht : t.h_total ?? ht;
                    const lineRate = Math.floor(t.pixel_clock_khz * 1000 / lineTotal) / 1000;
                    rates.h_rate_khz.value = separate && p.margins ? lineRate :
                        p.manual?.h_rate_khz ?? p.h_rate_khz ?? lineRate;
                    for (const {axis,front,sync,sign,size,style} of axes) {
                        const v = axis === "v";
                        const count = Number((v ? height : width).value);
                        const blank = v ? t.frame_v_blanking ?? t.v_blank : t.h_blanking ?? t.h_blank;
                        front.value = v ? t.frame_v_front_porch ?? t.v_front_porch : t.h_front_porch;
                        sync.value = v ? t.frame_v_sync_width ?? t.v_sync_width : t.h_sync_width;
                        sign.value = t[axis+"_sync_positive"] ? "+" : "-";
                        size.value = blank + axisOffset(style.value, count, front.value, sync.value);
                    }
                    current = t;
                    started = true;
                    finish(true);
                };
            };
        };
        // A millihertz can span multiple ticks. Opening a signal or selecting
        // a different driver alone keeps the exact tick until an input changes.
        transition.rateSource = () => method.value === "manual" ? (current ? "pixel_clock_khz" : source) :
            method.value === "gtf" ? source : "refresh_hz";
        transition.applyBorders = (params, calculate) => {
            if (calculate) params.margins = true;
            else if (carried && params.target === carried.request.target &&
                     params.extension_index === carried.request.extension_index && params.method.startsWith("manual"))
                Object.assign(params, carried.borders);
        };
        return transition;
    }

    function planForm() {
        const upload = node("input", {type:"file",accept:".json,application/json"});
        const code = node("textarea", {class:"ew-plan",rows:9,spellcheck:false,
            placeholder:'[{"type":"cap_refresh","params":{"max_hz":100}}]'});
        const el = node("div", {class:"ew-fields", oninput:clearGroupError},
            hint("Load a CLI edit plan or paste a JSON array. Operations run in order on the browser copy. Review the combined changes before accepting."),
            labelled("Plan file",upload), labelled("JSON operations",code));
        for (const field of el.querySelectorAll("label")) field.classList.add("ew-wide");
        return {el,read:()=>{
            if (upload.files.length && code.value.trim()) invalid(code,"Choose one source. Clear either the file or the pasted text.");
            if (!upload.files.length && !code.value.trim()) invalid(code,"Choose a plan or enter JSON operations.");
            const plan = upload.files[0] || new Blob([code.value],{type:"application/json"});
            if (plan.size > 1048576) invalid(upload.files.length ? upload : code, "Use a plan no larger than 1 MiB.");
            return plan;
        }};
    }

    const SPEAKER_GROUPS = [
        ["Main bed", ["fl_fr", "lfe", "fc", "bl_br", "bc", "flc_frc", "flw_frw", "sil_sir", "lfe2"]],
        ["Height / top", ["tpfl_tpfr", "tpc", "tpfc", "tpbc", "tpsil_tpsir", "tpbl_tpbr"]],
        ["Bottom", ["btfc", "btfl_btfr"]],
        ["Surround / legacy aliases", ["ls_rs", "rlc_rrc", "tpls_tprs"]],
    ];
    const ALL_SPEAKERS = [
        "fl_fr", "lfe", "fc", "bl_br", "bc", "flc_frc", "rlc_rrc", "flw_frw",
        "tpfl_tpfr", "tpc", "tpfc", "ls_rs", "lfe2", "tpbc", "sil_sir", "tpsil_tpsir",
        "tpbl_tpbr", "btfc", "btfl_btfr", "tpls_tprs",
    ];
    function speakerMaskGroup(heading, speakerList, initialMask, {preserveAbove = 0, hintText = ""} = {}) {
        const boxes = {};
        const group = node("fieldset", {class: "ew-checks ew-wide", role: "group"}, node("legend", {}, heading));
        speakerList.forEach((name, bit) => {
            const cb = node("input", {type: "checkbox", checked: Boolean(initialMask & (1 << bit))});
            cb.dataset.field = name;
            attachTooltip(cb, name);
            boxes[name] = {cb, bit};
            group.append(node("label", {}, cb, labelOf(name)));
        });
        const readout = node("small", {class: "ew-hint", "aria-live": "polite"});
        const computeMask = () => {
            let mask = initialMask & preserveAbove;
            for (const {cb, bit} of Object.values(boxes)) if (cb.checked) mask |= (1 << bit);
            return mask;
        };
        const refresh = () => {
            const m = computeMask();
            readout.textContent = "Mask 0x" + m.toString(16).toUpperCase().padStart(6, "0") + (hintText ? " · " + hintText : "");
        };
        group.addEventListener("change", refresh);
        refresh();
        group.append(readout);
        return {el: group, boxes, getMask: computeMask, refresh};
    }

    function speakerAllocationForm(ctx) {
        const {catalog, fixed = {}, current = {}} = ctx;
        const el = node("div", {class: "ew-fields"});
        if (explain.set_speaker_allocation) el.append(hint(explain.set_speaker_allocation));
        const presetNames = {
            stereo: "Stereo", "4.0": "4.0", "5.0": "5.0", "7.0": "7.0",
            "linux-5.1": "5.1 (Linux/CTA-861-J)", "linux-7.1": "7.1 (Linux/CTA-861-J)",
            "5.1": "5.1 (Annex V)", "7.1": "7.1 (Annex V)",
            "legacy-5.1": "Legacy 5.1", "legacy-7.1": "Legacy 7.1",
            "annex-v-5.1": "Annex V 5.1", "annex-v-7.1": "Annex V 7.1",
        };
        const boxes = {};
        const primaryPresets = node("div", {class: "ew-inline ew-wide"});
        const legacyPresets = node("div", {class: "ew-inline"});
        const applyPreset = positions => {
            for (const [name, cb] of Object.entries(boxes)) cb.checked = Boolean(positions && positions.includes(name));
            el.dispatchEvent(new Event("change", {bubbles: true}));
        };
        for (const [key, positions] of Object.entries(catalog.speaker_layouts || {})) {
            const btn = button(presetNames[key] || pretty(key), () => applyPreset(positions));
            const target = key.startsWith("legacy-") || key.startsWith("annex-v-") || key === "5.1" || key === "7.1" ?
                legacyPresets : primaryPresets;
            target.append(btn);
        }
        primaryPresets.append(button("Clear all", () => {
            clearReserved.checked = false;
            applyPreset([]);
        }));
        el.append(primaryPresets);
        const clearReserved = node("input", {type: "checkbox", "aria-label": labels.clear_reserved_bits});
        clearReserved.dataset.field = "clear_reserved_bits";
        const compat = cruDetails("Legacy / Annex V presets & reserved bits");
        if (legacyPresets.childElementCount) compat.append(legacyPresets);
        compat.append(node("label", {class: "ew-toggle"}, clearReserved, labels.clear_reserved_bits));
        el.append(compat);
        for (const [heading, names] of SPEAKER_GROUPS) {
            const group = node("fieldset", {class: "ew-checks ew-wide", role: "group"}, node("legend", {}, heading));
            for (const name of names) {
                const cb = node("input", {type: "checkbox", checked: Boolean(current[name])});
                cb.dataset.field = name;
                attachTooltip(cb, name);
                boxes[name] = cb;
                group.append(node("label", {}, cb, labelOf(name)));
            }
            el.append(group);
        }
        return {el, read: () => {
            const params = {...fixed};
            const hasExisting = fixed.record_index != null || ALL_SPEAKERS.some(name => name in current);
            for (const name of ALL_SPEAKERS) {
                const val = boxes[name].checked;
                if (!hasExisting) {
                    if (val) params[name] = true;
                } else if (val !== Boolean(current[name])) {
                    params[name] = val;
                }
            }
            if (clearReserved.checked) params.clear_reserved_bits = true;
            return params;
        }};
    }

    const COLORIMETRY_GROUPS = [
        ["Standard & xvYCC", ["xvycc601", "xvycc709", "sycc601", "opycc601", "oprgb", "default_rgb", "srgb"]],
        ["Wide gamut & HDR", ["bt2020_cycc", "bt2020_ycc", "bt2020_rgb", "dci_p3", "ictcp"]],
        ["Gamut metadata profile", ["md0"]],
    ];
    function colorimetryForm(ctx) {
        const {fixed = {}, current = {}} = ctx;
        const el = node("div", {class: "ew-fields"});
        el.append(hint("Select supported colorimetry spaces and transfer encodings. Reserved metadata bits are separated under compatibility options."));
        const boxes = {};
        if (fixed.record_index == null) {
            el.append(button("Use standard defaults (xvYCC + MD0)", () => {
                for (const [name, cb] of Object.entries(boxes)) {
                    cb.checked = ["xvycc601", "xvycc709", "md0"].includes(name);
                }
                allow.checked = false;
                syncAllow();
            }));
        }
        for (const [heading, names] of COLORIMETRY_GROUPS) {
            const group = node("fieldset", {class: "ew-checks ew-wide", role: "group"}, node("legend", {}, heading));
            for (const name of names) {
                const cb = node("input", {type: "checkbox", checked: Boolean(current[name])});
                cb.dataset.field = name;
                attachTooltip(cb, name);
                boxes[name] = cb;
                group.append(node("label", {}, cb, labelOf(name)));
            }
            el.append(group);
        }
        const reserved = ["md1", "md2", "md3"];
        const allow = node("input", {type: "checkbox", "aria-label": "Allow reserved metadata bits in offline draft"});
        allow.dataset.field = "allow_unassigned";
        const resBoxes = {};
        const resGroup = node("fieldset", {class: "ew-checks", role: "group"}, node("legend", {}, "Reserved metadata bits"));
        for (const name of reserved) {
            const cb = node("input", {type: "checkbox", checked: Boolean(current[name])});
            cb.dataset.field = name;
            resBoxes[name] = cb;
            resGroup.append(node("label", {}, cb, labelOf(name)));
        }
        const syncAllow = () => {
            for (const name of reserved) {
                resBoxes[name].disabled = !allow.checked && !current[name];
                if (resBoxes[name].disabled) resBoxes[name].checked = false;
            }
        };
        allow.addEventListener("change", syncAllow);
        syncAllow();
        const compat = cruDetails("Reserved metadata bits (offline draft only)",
            node("label", {class: "ew-toggle"}, allow, "Allow reserved metadata bits in offline draft"), resGroup);
        if (reserved.some(name => current[name])) compat.open = true;
        el.append(compat);
        return {el, read: () => {
            const params = {...fixed};
            const hasExisting = fixed.record_index != null || Object.keys(current).length > 0;
            for (const [name, cb] of Object.entries(boxes)) {
                if (!hasExisting) {
                    if (cb.checked) params[name] = true;
                } else if (cb.checked !== Boolean(current[name])) {
                    params[name] = cb.checked;
                }
            }
            let setReserved = false;
            for (const name of reserved) {
                const val = resBoxes[name].checked;
                if (val && !current[name]) {
                    if (!allow.checked) invalid(allow, "Enable 'Allow reserved metadata bits in offline draft' before setting " + name.toUpperCase() + ".");
                    params[name] = true;
                    setReserved = true;
                } else if (!val && current[name]) {
                    params[name] = false;
                }
            }
            if (setReserved) params.allow_unassigned = true;
            return params;
        }};
    }

    function y420MapForm(ctx) {
        const {doc, catalog, fixed = {}, initial = {}, current = {}} = ctx;
        const el = node("div", {class: "ew-fields"});
        el.append(hint(explain.set_y420_capability_map));
        const svds = collectRegularSvds(doc);
        const selectedSet = new Set(initial.svd_indices ?? current.svd_indices ?? []);
        const allModes = node("input", {type: "checkbox", checked: Boolean(initial.all_modes ?? current.all_modes)});
        allModes.dataset.field = "all_modes";
        el.append(node("label", {class: "ew-toggle ew-wide"}, allModes, "All regular TV resolutions support YCbCr 4:2:0"));
        const group = node("fieldset", {class: "ew-checks ew-wide", role: "group"},
            node("legend", {}, "Regular TV resolutions (1-based positions across all CTA sections)"));
        const boxes = [];
        if (svds.length) {
            svds.forEach((item, idx) => {
                const mode = catalog?.cta_modes?.[item.vic];
                const text = (idx + 1) + " · VIC " + item.vic +
                    (mode ? " · " + mode.width + " × " + mode.height + (mode.interlaced ? "i " : "p ") + mode.refresh_hz + " Hz" : " · unassigned") +
                    (item.native ? " · Native" : "");
                const cb = node("input", {type: "checkbox", checked: selectedSet.has(idx)});
                cb.dataset.svdIndex = String(idx);
                boxes.push({cb, idx});
                group.append(node("label", {}, cb, text));
            });
        } else {
            group.append(hint("No regular TV resolutions found in this document."));
        }
        const actions = node("div", {class: "ew-inline ew-wide"},
            button("Select all", () => { for (const {cb} of boxes) if (!cb.disabled) cb.checked = true; }),
            button("Clear all", () => { for (const {cb} of boxes) cb.checked = false; }));
        const sync = () => {
            group.disabled = allModes.checked;
            for (const {cb} of boxes) cb.disabled = allModes.checked;
        };
        allModes.addEventListener("change", sync);
        sync();
        el.append(actions, group);
        return {el, read: () => {
            if (allModes.checked) return {...fixed, svd_indices: [], all_modes: true};
            const indices = boxes.filter(b => b.cb.checked).map(b => b.idx);
            if (indices.some(i => i >= 240)) {
                const bad = boxes.find(b => b.cb.checked && b.idx >= 240);
                invalid(bad.cb, "Partial 4:2:0 maps can only select positions 1–240. Use All regular TV resolutions instead.");
            }
            return {...fixed, svd_indices: indices, all_modes: false};
        }};
    }

    function videoPreferencesForm(ctx) {
        const {doc, catalog, fixed = {}, initial = {}} = ctx;
        const el = node("div", {class: "ew-fields"});
        el.append(hint(explain.set_video_preferences));
        const optionsList = collectVideoReferences(doc, catalog);
        const byCode = new Map(optionsList);
        const values = Array.isArray(initial.references) ? [...initial.references] : [];
        const wrap = node("div", {class: "ew-list-rows ew-wide"});
        const group = node("fieldset", {class: "ew-list ew-wide", role: "group"},
            node("legend", {}, "Preferred formats (highest priority first)"), wrap);
        const render = (focusIdx = -1) => {
            wrap.replaceChildren();
            values.forEach((code, i) => {
                const items = [...optionsList];
                if (!byCode.has(code)) items.push([code, code + " · Existing reference"]);
                const select = choices(items, code);
                select.setAttribute("aria-label", "Preferred video format " + (i + 1));
                select.addEventListener("change", () => { values[i] = Number(select.value); });
                const up = button("↑", () => {
                    if (i === 0) return;
                    [values[i - 1], values[i]] = [values[i], values[i - 1]];
                    render(i - 1);
                }, "ew-button ew-arrow");
                const down = button("↓", () => {
                    if (i === values.length - 1) return;
                    [values[i + 1], values[i]] = [values[i], values[i + 1]];
                    render(i + 1);
                }, "ew-button ew-arrow");
                up.disabled = i === 0;
                down.disabled = i === values.length - 1;
                up.setAttribute("aria-label", "Move preference " + (i + 1) + " up");
                down.setAttribute("aria-label", "Move preference " + (i + 1) + " down");
                const remove = button("Remove", () => { values.splice(i, 1); render(Math.max(0, i - 1)); });
                remove.setAttribute("aria-label", "Remove preference " + (i + 1));
                wrap.append(node("div", {class: "ew-row"}, node("span", {}, (i + 1) + "."), select, node("div", {class: "ew-inline"}, up, down, remove)));
            });
            if (!values.length) wrap.append(hint("No preferences set. Saving with an empty list removes the block."));
            if (focusIdx >= 0) wrap.querySelectorAll("select")[focusIdx]?.focus();
        };
        const addBtn = button("+ Add preference", () => {
            const next = optionsList.find(([code]) => !values.includes(code));
            if (!next) {
                if (!optionsList.length) throw new Error("Add a TV resolution or detailed timing before adding preferences.");
                throw new Error("All available video references are already listed.");
            }
            values.push(next[0]);
            render(values.length - 1);
        });
        addBtn.disabled = !optionsList.length;
        el.append(group, addBtn);
        render();
        return {el, read: () => {
            const seen = new Set();
            const selects = wrap.querySelectorAll("select");
            for (let i = 0; i < values.length; i++) {
                if (seen.has(values[i])) invalid(selects[i], "Video preference " + values[i] + " is listed more than once.");
                seen.add(values[i]);
            }
            return {...fixed, references: values};
        }};
    }

    function dolbyVisionForm(ctx) {
        const {fixed = {}, current = {}} = ctx;
        const el = node("div", {class: "ew-fields"});
        el.append(hint(explain.set_dolby_vision));
        const existingVersion = current.version != null ? Number(current.version) : null;
        if (existingVersion != null) {
            const parts = ["Version " + existingVersion];
            if (current.dm_version != null) parts.push("DM v" + current.dm_version + (current.dm_minor_version != null ? "." + current.dm_minor_version : ""));
            if (current.red_x || current.green_x || current.blue_x) {
                parts.push("Primaries R(" + current.red_x.toFixed(4) + ", " + current.red_y.toFixed(4) +
                    ") G(" + current.green_x.toFixed(4) + ", " + current.green_y.toFixed(4) +
                    ") B(" + current.blue_x.toFixed(4) + ", " + current.blue_y.toFixed(4) + ")");
            }
            if (current.white_x != null && current.white_y != null) {
                parts.push("W(" + current.white_x.toFixed(4) + ", " + current.white_y.toFixed(4) + ")");
            }
            if (current.target_min_nits != null || current.target_max_nits != null) {
                parts.push("Luminance " + (current.target_min_nits ?? "—") + "–" + (current.target_max_nits ?? "—") + " cd/m²");
            }
            el.append(node("p", {class: "ew-note ew-wide"}, parts.join(" · ")));
        }
        const versionSel = choices([[0, "Version 0 (20 bytes, PQ)"], [1, "Version 1 (10/13 bytes, nits)"], [2, "Version 2 (10+ bytes, PQ)"]],
            existingVersion ?? 2);
        versionSel.dataset.field = "version";
        if (existingVersion != null) versionSel.disabled = true;
        el.append(labelled("Dolby Vision version", versionSel));

        const dimming = choices([["", current.global_dimming == null ? "Leave unchanged" : "Current " + (current.global_dimming ? "Yes" : "No")],
            ["true", "Yes"], ["false", "No"]], "");
        dimming.dataset.field = "global_dimming";
        const y422 = choices([["", current.yuv422_12bit == null ? "Leave unchanged" : "Current " + (current.yuv422_12bit ? "Yes" : "No")],
            ["true", "Yes"], ["false", "No"]], "");
        y422.dataset.field = "yuv422_12bit";
        el.append(labelled(labels.global_dimming, dimming), labelled(labels.yuv422_12bit, y422));

        const lumMode = choices([["nits", "Luminance in cd/m² (recommended)"], ["pq", "12-bit PQ codes (v0/v2 only)"]], "nits");
        el.append(labelled("Target luminance input", lumMode));

        const numField = (name, label, placeholder) => {
            const input = node("input", {type: "text", inputMode: "decimal", autocomplete: "off", placeholder});
            input.dataset.field = name;
            return {el: labelled(label, input), control: input};
        };
        const minNits = numField("target_min_nits", labels.target_min_nits, current.target_min_nits != null ? "Current " + current.target_min_nits : "Leave unchanged");
        const maxNits = numField("target_max_nits", labels.target_max_nits, current.target_max_nits != null ? "Current " + current.target_max_nits : "Leave unchanged");
        const minPq = numField("target_min_pq", labels.target_min_pq, current.target_min_pq != null ? "Current " + current.target_min_pq : "Leave unchanged");
        const maxPq = numField("target_max_pq", labels.target_max_pq, current.target_max_pq != null ? "Current " + current.target_max_pq : "Leave unchanged");
        el.append(minNits.el, maxNits.el, minPq.el, maxPq.el);

        const payload = node("textarea", {rows: 2, spellcheck: false, placeholder: "Optional full replacement starting with 46 D0 00"});
        payload.dataset.field = "payload";
        const compat = cruDetails("Replace complete payload (hex, advanced)",
            hint("Only fill this if replacing the entire Dolby Vision record including primaries. Overrides version checks below."),
            labelled("Full Dolby Vision payload (hex)", payload));
        el.append(compat);

        const origDimming = dimming.options[0].text;
        const origY422 = y422.options[0].text;
        const origMinPq = minPq.control.placeholder;
        const origMaxPq = maxPq.control.placeholder;
        const activeVersion = () => {
            const hex = payload.value.replace(/\s+/g, "");
            if (hex.length >= 8 && /^46d000/i.test(hex)) return parseInt(hex.slice(6, 8), 16) >> 5;
            return Number(versionSel.value);
        };
        const sync = () => {
            const hex = payload.value.replace(/\s+/g, "");
            const v = activeVersion();
            const isV1 = v === 1;
            const bytes = hex.length / 2;
            const payloadHasPq = Boolean(hex) && /^46d000(?:[\da-f]{2})+$/i.test(hex) &&
                ((v === 0 && bytes === 20) || (v === 2 && bytes >= 10 && bytes <= 30));
            const pqOpt = lumMode.querySelector('option[value="pq"]');
            if (pqOpt) pqOpt.disabled = isV1;
            if (hex) {
                lumMode.value = payloadHasPq ? "pq" : "nits";
            } else if (isV1 && lumMode.value === "pq") {
                lumMode.value = "nits";
            }
            const usePq = hex ? payloadHasPq : (lumMode.value === "pq" && !isV1);
            const sourceHint = hex ? "Use payload value" : "";
            dimming.options[0].text = sourceHint || origDimming;
            y422.options[0].text = sourceHint || origY422;
            minPq.control.placeholder = sourceHint || origMinPq;
            maxPq.control.placeholder = sourceHint || origMaxPq;
            minNits.el.hidden = maxNits.el.hidden = usePq;
            minNits.control.disabled = maxNits.control.disabled = usePq;
            minPq.el.hidden = maxPq.el.hidden = !usePq;
            minPq.control.disabled = maxPq.control.disabled = !usePq;
            if (!usePq) {
                for (const ctrl of [minPq.control, maxPq.control]) {
                    ctrl.value = "";
                    ctrl.removeAttribute("aria-invalid");
                }
            }
        };
        lumMode.addEventListener("change", sync);
        versionSel.addEventListener("change", sync);
        payload.addEventListener("input", sync);
        sync();

        return {el, read: () => {
            const params = {...fixed};
            const hex = payload.value.replace(/\s+/g, "");
            if (hex) {
                if (!/^(?:[\da-f]{2})+$/i.test(hex) || !/^46d000/i.test(hex)) {
                    compat.open = true;
                    invalid(payload, "Full Dolby Vision payload must be even-length hex starting with 46 D0 00.");
                }
                params.payload = hex;
            } else if (existingVersion == null) {
                params.version = Number(versionSel.value);
            }
            if (dimming.value) params.global_dimming = dimming.value === "true";
            if (y422.value) params.yuv422_12bit = y422.value === "true";
            const v = activeVersion();
            if (!minNits.el.hidden) {
                if (minNits.control.value.trim()) {
                    const n = numeric(minNits.control, false, labels.target_min_nits);
                    const hi = v === 1 ? 1 : 10000;
                    if (n < 0 || n > hi) invalid(minNits.control, labels.target_min_nits + " must be 0–" + hi + " cd/m² for Dolby Vision v" + v + ".");
                    params.target_min_nits = n;
                }
                if (maxNits.control.value.trim()) {
                    const n = numeric(maxNits.control, false, labels.target_max_nits);
                    const lo = v === 1 ? 100 : 0, hi = v === 1 ? 6450 : 10000;
                    if (n < lo || n > hi) invalid(maxNits.control, labels.target_max_nits + " must be " + lo + "–" + hi + " cd/m² for Dolby Vision v" + v + ".");
                    params.target_max_nits = n;
                }
            } else {
                if (minPq.control.value.trim()) {
                    const n = numeric(minPq.control, true, labels.target_min_pq);
                    if (n < 0 || n > 4095) invalid(minPq.control, "Minimum PQ code must be 0–4095.");
                    if (v === 2 && (n > 620 || n % 20 !== 0)) invalid(minPq.control, "Dolby Vision v2 minimum PQ must be 0–620 in steps of 20.");
                    params.target_min_pq = n;
                }
                if (maxPq.control.value.trim()) {
                    const n = numeric(maxPq.control, true, labels.target_max_pq);
                    if (n < 0 || n > 4095) invalid(maxPq.control, "Maximum PQ code must be 0–4095.");
                    if (v === 2 && (n < 2055 || n > 4070 || (n - 2055) % 65 !== 0)) invalid(maxPq.control, "Dolby Vision v2 maximum PQ must be 2055–4070 in steps of 65.");
                    params.target_max_pq = n;
                }
            }
            return params;
        }};
    }

    function roomConfigForm(ctx) {
        const {fixed = {}, current = {}, initial = {}} = ctx;
        const d = {...current, ...initial};
        const el = node("div", {class: "ew-fields"});
        el.append(hint(explain.set_room_configuration));
        const maskVal = Number(d.speaker_mask ?? 0);
        const maskGroup = speakerMaskGroup("Room speakers (positions 1–19)", ALL_SPEAKERS.slice(0, 19), maskVal,
            {preserveAbove: 0xF80000, hintText: "Reserved bits 19–23 cannot be added"});
        el.append(maskGroup.el);

        const countInput = node("input", {type: "text", inputMode: "numeric", placeholder: "Optional (1–32)", value: d.speaker_count ?? ""});
        countInput.dataset.field = "speaker_count";
        el.append(labelled("Speaker count (1–32)", countInput));

        const hasLoc = node("input", {type: "checkbox", checked: Boolean(d.has_locations)});
        hasLoc.dataset.field = "has_locations";
        const clearLoc = node("input", {type: "checkbox"});
        clearLoc.dataset.field = "clear_locations";
        hasLoc.addEventListener("change", () => { if (hasLoc.checked) clearLoc.checked = false; });
        clearLoc.addEventListener("change", () => { if (clearLoc.checked) hasLoc.checked = false; });
        el.append(node("label", {class: "ew-toggle"}, hasLoc, "Has Speaker Location Data Block"),
            node("label", {class: "ew-toggle"}, clearLoc, labels.clear_locations));

        const triplet = (legend, vals, decimal = false, fieldPrefix = "") => {
            const axes = ["X", "Y", "Z"];
            const inputs = axes.map((axis, i) => {
                const inp = node("input", {type: "text", inputMode: decimal ? "decimal" : "numeric", value: vals?.[i] ?? "", placeholder: "Optional"});
                inp.dataset.field = fieldPrefix + axis.toLowerCase();
                return {inp, axis};
            });
            const fs = node("fieldset", {class: "ew-triplet ew-wide", oninput: clearGroupError}, node("legend", {}, legend),
                ...inputs.map(({inp, axis}) => labelled(axis, inp)));
            return {el: fs, inputs};
        };
        const maxDm = triplet("Room axis maxima (decimetres, 1–255)", d.maximum_dm, false, "room_max_");
        const dispPos = triplet("Display position (fractions of maxima, −2 to <2 in 1/64 steps)", d.display_position, true, "disp_pos_");
        el.append(maxDm.el, dispPos.el);

        const readTriple = (t, isFloat, lo, hi, label) => {
            const raw = t.inputs.map(x => x.inp.value.trim());
            if (raw.every(v => !v)) return undefined;
            const miss = raw.indexOf("");
            if (miss !== -1) invalid(t.inputs[miss].inp, "Complete all three values (X, Y, Z) for " + label + ".");
            return t.inputs.map(({inp, axis}) => {
                const n = numeric(inp, !isFloat, label + " " + axis);
                if (n < lo || (isFloat ? n >= hi : n > hi)) {
                    invalid(inp, label + " " + axis + " must be " + lo + (isFloat ? " to less than " + hi : "–" + hi) + ".");
                }
                if (isFloat && Math.abs(Math.round(n * 64) - n * 64) > 1e-6) {
                    invalid(inp, label + " " + axis + " must be a multiple of 1/64 (0.015625).");
                }
                return n;
            });
        };
        return {el, read: () => {
            const params = {...fixed, speaker_mask: maskGroup.getMask(), has_locations: hasLoc.checked};
            if (countInput.value.trim()) {
                const cnt = numeric(countInput, true, "Speaker count");
                if (cnt < 1 || cnt > 32) invalid(countInput, "Speaker count must be 1–32.");
                params.speaker_count = cnt;
            }
            if (clearLoc.checked) {
                if (hasLoc.checked) invalid(clearLoc, "Uncheck 'Has Speaker Location Data Block' when clearing speaker locations.");
                params.clear_locations = true;
            }
            const dm = readTriple(maxDm, false, 1, 255, "Room axis maxima");
            if (dm) params.maximum_dm = dm;
            const pos = readTriple(dispPos, true, -2, 2, "Display position");
            if (pos) {
                if (!dm) invalid(maxDm.inputs[0].inp, "Display position requires room axis maxima (X, Y, Z).");
                if (!hasLoc.checked) invalid(hasLoc, "Display position requires 'Has Speaker Location Data Block' enabled.");
                params.display_position = pos;
            }
            return params;
        }};
    }

    function hdmiAudioForm(ctx) {
        const {catalog, fixed = {}, initial = {}, current = {}} = ctx;
        const d = {...current, ...initial};
        const el = node("div", {class: "ew-fields"});
        el.append(hint(explain.set_hdmi_audio));

        const maxStreams = choices([[1, "Single stream"], [2, "2 streams"], [3, "3 streams"], [4, "4 streams"]], d.max_streams ?? 1);
        maxStreams.dataset.field = "max_streams";
        const nonMixed = node("input", {type: "checkbox", checked: Boolean(d.non_mixed)});
        nonMixed.dataset.field = "non_mixed";
        const nonMixedLabel = node("label", {class: "ew-toggle"}, nonMixed, "Non-mixed multistream audio");
        el.append(labelled("Maximum audio streams", maxStreams), nonMixedLabel);

        const layoutMax = {1: 12, 2: 24, 3: 32};
        const layoutSel = choices([[1, "10.2 channels (9–12 ch)"], [2, "22.2 channels (9–24 ch)"], [3, "30.2 channels (9–32 ch)"]], d.layout ?? 1);
        layoutSel.dataset.field = "layout";
        const layoutWrap = labelled("3D speaker layout", layoutSel);

        const maskGroup = speakerMaskGroup("HDMI 3D speaker positions", ALL_SPEAKERS, Number(d.speaker_mask ?? 0),
            {preserveAbove: 0x100000});

        const rows = [];
        const listWrap = node("div", {class: "ew-list-rows"});
        const listGroup = node("fieldset", {class: "ew-list ew-wide", role: "group"},
            node("legend", {}, "HDMI 3D audio descriptors (0–6 rows)"), listWrap);
        const addRow = seed => {
            const fmt = choices([[1, "1 · LPCM"], [9, "9 · One Bit Audio"]], seed?.[0] ?? 1);
            fmt.setAttribute("aria-label", "Audio format");
            const ch = node("input", {type: "text", inputMode: "numeric", value: seed?.[1] ?? 10, placeholder: "9–32"});
            ch.dataset.field = "channels";
            ch.setAttribute("aria-label", "Channels (9–32)");
            const rates = checkGroup("Sample rates (kHz)", catalog.sample_rates.map(r => [r, r + " kHz"]), seed?.[2] || [48]);
            const depths = checkGroup("LPCM sample sizes", [[1, "16 bits"], [2, "20 bits"], [4, "24 bits"]],
                (seed?.[0] ?? 1) === 1 ? [1, 2, 4].filter(bit => bit & (seed?.[3] ?? 0)) : []);
            const obaFlags = node("input", {type: "text", inputMode: "numeric", value: seed?.[0] === 9 ? (seed?.[3] ?? 0) : 0, placeholder: "0–255"});
            obaFlags.setAttribute("aria-label", "One Bit Audio format flags (0–255)");
            const obaWrap = labelled("One Bit Audio flags (0–255)", obaFlags);
            const syncFmt = () => {
                const lpcm = fmt.value === "1";
                depths.el.hidden = !lpcm;
                obaWrap.hidden = lpcm;
            };
            fmt.addEventListener("change", syncFmt);
            syncFmt();
            const rowEl = node("div", {class: "ew-data-row"}, labelled("Format", fmt), labelled("Channels (9–32)", ch), rates.el, depths.el, obaWrap);
            const entry = {el: rowEl, fmt, ch, rates, depths, obaFlags};
            const remove = button("Remove", () => {
                const idx = rows.indexOf(entry);
                if (idx !== -1) rows.splice(idx, 1);
                rowEl.remove();
                syncSection();
            });
            rowEl.append(remove);
            rows.push(entry);
            listWrap.append(rowEl);
        };
        const addBtn = button("+ Add 3D audio row", () => {
            if (rows.length >= 6) return;
            addRow(null);
            syncSection();
        });
        for (const row of d.descriptors || []) addRow(row);
        listGroup.append(addBtn);

        const clearReserved = node("input", {type: "checkbox", "aria-label": "Clear unused reserved bits"});
        clearReserved.dataset.field = "clear_reserved_bits";
        const compat = cruDetails("Compatibility options",
            node("label", {class: "ew-toggle"}, clearReserved, "Clear unused reserved header/descriptor bits"));

        const syncSection = () => {
            nonMixedLabel.hidden = Number(maxStreams.value) < 2;
            if (nonMixedLabel.hidden) nonMixed.checked = false;
            const hasRows = rows.length > 0;
            layoutWrap.hidden = maskGroup.el.hidden = !hasRows;
            addBtn.disabled = rows.length >= 6;
        };
        maxStreams.addEventListener("change", syncSection);
        syncSection();
        el.append(listGroup, layoutWrap, maskGroup.el, compat);

        return {el, read: () => {
            const streams = Number(maxStreams.value);
            const params = {...fixed, max_streams: streams, non_mixed: streams >= 2 && nonMixed.checked};
            if (clearReserved.checked) params.clear_reserved_bits = true;
            if (rows.length) {
                const layout = Number(layoutSel.value);
                const maxCh = layoutMax[layout] || 32;
                const descriptors = rows.map((entry, idx) => {
                    const code = Number(entry.fmt.value);
                    const ch = numeric(entry.ch, true, "Row " + (idx + 1) + " channels");
                    if (ch < 9 || ch > maxCh) {
                        invalid(entry.ch, "Row " + (idx + 1) + " channels must be 9–" + maxCh + " for the selected " +
                            layoutSel.selectedOptions[0].text + " layout.");
                    }
                    const rates = entry.rates.read();
                    if (!rates.length) invalid(entry.rates.controls[0].input, "Row " + (idx + 1) + " needs at least one sample rate.");
                    let info;
                    if (code === 1) {
                        info = entry.depths.read().reduce((m, b) => m | b, 0);
                        if (!info) invalid(entry.depths.controls[0].input, "Row " + (idx + 1) + " LPCM needs at least one bit depth (16, 20, or 24 bits).");
                    } else {
                        info = numeric(entry.obaFlags, true, "Row " + (idx + 1) + " format flags");
                        if (info < 0 || info > 255) invalid(entry.obaFlags, "Format flags must be 0–255.");
                    }
                    return [code, ch, rates, info];
                });
                const mask = maskGroup.getMask();
                if (!mask) invalid(Object.values(maskGroup.boxes)[0].cb, "Select at least one speaker position for HDMI 3D audio.");
                params.descriptors = descriptors;
                params.speaker_mask = mask;
                params.layout = layout;
            } else if ((d.descriptors || []).length) {
                params.descriptors = [];
            }
            return params;
        }};
    }

    function displayIdParamsForm(ctx) {
        const {ext, fixed = {}, current = {}} = ctx;
        const v2 = ext?.decoded?.version_major === 2;
        const creating = Boolean(fixed.create);
        const el = node("div", {class: "ew-fields"});
        el.append(hint(explain.set_displayid_parameters));
        const unit = v2 && (ext?.records || []).some(r => r.tag === 0x21 && (r.revision & 128)) ? 1000 : 100;

        const field = (name, label, value, integer = true, req = false, placeholder = null) => {
            const input = node("input", {type: "text", inputMode: integer ? "numeric" : "decimal", autocomplete: "off",
                value: value ?? "", placeholder: placeholder ?? (req ? "Required" : (current[name] != null ? "Current " + current[name] : "Leave unchanged"))});
            input.dataset.field = name;
            return {el: labelled(label + (req ? " *" : ""), input, tooltipKeyFor(name, "set_displayid_parameters")), control: input,
                read: () => {
                    if (!input.value.trim()) {
                        if (req) invalid(input, label + " is required.");
                        return undefined;
                    }
                    return numeric(input, integer, label);
                }};
        };
        const hw = field("h_image_size_um", "Image width (µm, step " + unit + ")", undefined);
        const vw = field("v_image_size_um", "Image height (µm, step " + unit + ")", undefined);
        const hp = field("h_pixel_count", "Native pixel width", undefined);
        const vp = field("v_pixel_count", "Native pixel height", undefined);
        const gamma = field("gamma", "Gamma (1.00–3.54, step 0.01)", undefined, false);
        const clearGamma = node("input", {type: "checkbox"});
        clearGamma.dataset.field = "clear_gamma";
        clearGamma.addEventListener("change", () => { gamma.control.disabled = clearGamma.checked; if (clearGamma.checked) gamma.control.value = ""; });
        el.append(hw.el, vw.el, hp.el, vp.el, gamma.el, node("label", {class: "ew-toggle"}, clearGamma, labels.clear_gamma));

        let aspect, depth1, native1, native2, copyBase, chromaInputs, maxLum, peakLum, minLum, clearLum, roundLum, techSel, darkSel;
        if (v2) {
            native2 = choices([["", "Leave unchanged"], [0, "Unspecified"], ...[6, 8, 10, 12, 16].map(n => [n, n + " bpc"])], "");
            native2.dataset.field = "native_color_depth";
            el.append(labelled("Native panel color depth", native2));
            copyBase = node("input", {type: "checkbox"});
            copyBase.dataset.field = "copy_base_chromaticity";
            el.append(node("label", {class: "ew-toggle ew-wide"}, copyBase, labels.copy_base_chromaticity));
            const coordLabels = ["Red x", "Red y", "Green x", "Green y", "Blue x", "Blue y", "White x", "White y"];
            const existingCoords = current.chromaticity || [];
            chromaInputs = coordLabels.map((lbl, i) => {
                const inp = node("input", {type: "text", inputMode: "decimal", autocomplete: "off",
                    placeholder: creating ? "Required (0–1)" : (existingCoords[i] != null ? "Current " + existingCoords[i] : "0–1")});
                inp.dataset.field = "chroma_" + i;
                return {inp, lbl};
            });
            const chromaGroup = node("fieldset", {class: "ew-checks ew-wide", role: "group"},
                node("legend", {}, "CIE 1931 chromaticity coordinates (order: R, G, B, W)" + (creating ? " *" : "")),
                ...chromaInputs.map(({inp, lbl}) => labelled(lbl, inp)));
            copyBase.addEventListener("change", () => {
                for (const {inp} of chromaInputs) inp.disabled = copyBase.checked;
            });
            el.append(chromaGroup);
            maxLum = field("max_luminance", labels.max_luminance, undefined, false);
            peakLum = field("peak_luminance", labels.peak_luminance, undefined, false);
            minLum = field("min_luminance", labels.min_luminance, undefined, false);
            clearLum = node("input", {type: "checkbox"});
            clearLum.dataset.field = "clear_luminance";
            clearLum.addEventListener("change", () => {
                for (const f of [maxLum, peakLum, minLum]) { f.control.disabled = clearLum.checked; if (clearLum.checked) f.control.value = ""; }
                if (v2 && lumModeBit) {
                    lumModeBit.disabled = clearLum.checked;
                    if (clearLum.checked) lumModeBit.checked = false;
                }
            });
            roundLum = node("input", {type: "checkbox"});
            roundLum.dataset.field = "round_to_nearest";
            techSel = choices([["", "Leave unchanged"], [0, "0 · Code 0 (unspecified)"], [1, "1 · Code 1"], [2, "2 · Code 2"]], "");
            techSel.dataset.field = "technology";
            darkSel = choices([["", "Leave unchanged"], ["true", "Yes"], ["false", "No"]], "");
            darkSel.dataset.field = "dark_theme";
            el.append(maxLum.el, peakLum.el, minLum.el,
                node("label", {class: "ew-toggle"}, clearLum, labels.clear_luminance),
                node("label", {class: "ew-toggle"}, roundLum, labels.round_to_nearest),
                labelled("Display technology", techSel), labelled(labels.dark_theme, darkSel));
        } else {
            aspect = field("aspect_ratio", "Aspect ratio (1.00–3.55)", undefined, false, creating);
            depth1 = field("color_depth", "Color depth (1–16 bpc)", undefined, true, creating);
            native1 = field("native_color_depth", "Native color depth (1–16 bpc)", undefined, true, creating);
            el.append(aspect.el, depth1.el, native1.el);
        }

        const featBits = Number(current.feature_bits ?? 0);
        const audioBit = node("input", {type: "checkbox", checked: Boolean(featBits & 128)});
        const colorCoordBit = node("input", {type: "checkbox", checked: Boolean(featBits & 64)});
        const lumModeBit = node("input", {type: "checkbox", checked: Boolean(featBits & 8)});
        const featGroup = node("fieldset", {class: "ew-checks ew-wide", role: "group"},
            node("legend", {}, "Feature flags"),
            node("label", {}, audioBit, "Audio support"),
            node("label", {}, colorCoordBit, "Use CIE 1976 u′, v′ coordinates (else CIE 1931 x, y)"),
            v2 ? node("label", {}, lumModeBit, "Native luminance mode enabled") : null);
        const featChanged = () => audioBit.checked !== Boolean(featBits & 128) ||
            colorCoordBit.checked !== Boolean(featBits & 64) ||
            (v2 && lumModeBit.checked !== Boolean(featBits & 8));
        el.append(featGroup);

        return {el, read: () => {
            const params = {...fixed};
            for (const [key, f] of [["h_image_size_um", hw], ["v_image_size_um", vw]]) {
                const val = f.read();
                if (val !== undefined) {
                    if (val < 0 || val > 65535 * unit || val % unit !== 0) {
                        invalid(f.control, labelOf(key) + " must be 0–" + (65535 * unit) + " µm in steps of " + unit + " µm.");
                    }
                    params[key] = val;
                }
            }
            const hpx = hp.read(), vpx = vp.read();
            if (hpx !== undefined) params.h_pixel_count = hpx;
            if (vpx !== undefined) params.v_pixel_count = vpx;
            if ((hpx !== undefined) !== (vpx !== undefined)) {
                invalid(hpx === undefined ? hp.control : vp.control, "Enter both native pixel width and height together.");
            }
            if (clearGamma.checked) params.clear_gamma = true;
            else {
                const g = gamma.read();
                if (g !== undefined) {
                    if (g < 1 || g > 3.54 || Math.abs(Math.round(g * 100) - g * 100) > 1e-6) {
                        invalid(gamma.control, "Gamma must be 1.00–3.54 in steps of 0.01.");
                    }
                    params.gamma = g;
                }
            }
            if (featChanged()) {
                let nextBits = featBits & (v2 ? ~0xC8 : ~0xC0);
                if (audioBit.checked) nextBits |= 128;
                if (colorCoordBit.checked) nextBits |= 64;
                if (v2 && lumModeBit.checked) nextBits |= 8;
                if (v2) nextBits &= ~16;
                params.feature_bits = nextBits;
            }
            if (v2) {
                if (native2.value !== "") params.native_color_depth = Number(native2.value);
                if (copyBase.checked) params.copy_base_chromaticity = true;
                else {
                    const rawCoords = chromaInputs.map(c => c.inp.value.trim());
                    if (rawCoords.some(Boolean) || creating) {
                        const miss = rawCoords.indexOf("");
                        if (miss !== -1) invalid(chromaInputs[miss].inp, "Complete all eight CIE coordinates (Red, Green, Blue, White x and y).");
                        params.chromaticity = chromaInputs.map(({inp, lbl}) => {
                            const n = numeric(inp, false, lbl);
                            if (n < 0 || n >= 1) invalid(inp, lbl + " must be 0 to less than 1.");
                            return n;
                        });
                    }
                }
                if (clearLum.checked) {
                    params.clear_luminance = true;
                    if (params.feature_bits !== undefined) params.feature_bits &= ~0x18;
                }
                else {
                    for (const [key, f] of [["max_luminance", maxLum], ["peak_luminance", peakLum], ["min_luminance", minLum]]) {
                        const n = f.read();
                        if (n !== undefined) {
                            if (n <= 0) invalid(f.control, labelOf(key) + " must be positive.");
                            params[key] = n;
                        }
                    }
                }
                if (roundLum.checked) params.round_to_nearest = true;
                if (techSel.value !== "") params.technology = Number(techSel.value);
                if (darkSel.value !== "") params.dark_theme = darkSel.value === "true";
            } else {
                const ar = aspect.read();
                if (ar !== undefined) {
                    if (ar < 1 || ar > 3.55 || Math.abs(Math.round(ar * 100) - ar * 100) > 1e-6) {
                        invalid(aspect.control, "Aspect ratio must be 1.00–3.55 in steps of 0.01.");
                    }
                    params.aspect_ratio = ar;
                }
                const d1 = depth1.read(), n1 = native1.read();
                if (d1 !== undefined) { if (d1 < 1 || d1 > 16) invalid(depth1.control, "Color depth must be 1–16 bpc."); params.color_depth = d1; }
                if (n1 !== undefined) { if (n1 < 1 || n1 > 16) invalid(native1.control, "Native color depth must be 1–16 bpc."); params.native_color_depth = n1; }
            }
            return params;
        }};
    }

    function infoframesForm(ctx) {
        const {fixed = {}, current = {}, initial = {}} = ctx;
        const el = node("div", {class: "ew-fields"});
        el.append(hint(explain.set_infoframes));
        const extraVsifs = node("input", {type: "text", inputMode: "numeric", value: current.additional_vsifs ?? 0});
        extraVsifs.dataset.field = "additional_vsifs";
        el.append(labelled(labels.additional_vsifs + " (0–255) *", extraVsifs));

        const typeNames = [[1, "Vendor-specific (VSIF)"], [2, "AVI"], [3, "Source product description"],
            [4, "Audio"], [5, "MPEG"], [6, "NTSC VBI"], [7, "Dynamic range and mastering"]];
        const rows = [];
        const wrap = node("div", {class: "ew-list-rows"});
        const group = node("fieldset", {class: "ew-list ew-wide", role: "group"},
            node("legend", {}, "InfoFrames (priority order)"), wrap);
        const addRow = seed => {
            const typeSel = choices(typeNames, seed?.[0] ?? 1);
            typeSel.setAttribute("aria-label", "InfoFrame type");
            const ouiInp = node("input", {type: "text", autocomplete: "off", spellcheck: false,
                placeholder: "AA-BB-CC", value: seed?.[1] != null ? formatHexOui(seed[1]) : ""});
            ouiInp.setAttribute("aria-label", "IEEE OUI (6 hex digits)");
            const ouiWrap = labelled("IEEE OUI (hex, e.g. 00-0C-03)", ouiInp);
            const hexInp = node("input", {type: "text", autocomplete: "off", spellcheck: false,
                placeholder: "Optional (max 7 bytes hex)", value: seed?.[2] ?? ""});
            hexInp.setAttribute("aria-label", "Extra vendor data (hex)");
            const hexWrap = labelled("Extra data (hex, max 7 bytes)", hexInp);
            const sync = () => {
                const vendor = typeSel.value === "1";
                ouiWrap.hidden = hexWrap.hidden = !vendor;
            };
            typeSel.addEventListener("change", sync);
            sync();
            const entry = {el: null, typeSel, ouiInp, hexInp};
            const up = button("↑", () => {
                const i = rows.indexOf(entry);
                if (i <= 0) return;
                [rows[i - 1], rows[i]] = [rows[i], rows[i - 1]];
                entry.el.previousElementSibling.before(entry.el);
            }, "ew-button ew-arrow");
            const down = button("↓", () => {
                const i = rows.indexOf(entry);
                if (i < 0 || i === rows.length - 1) return;
                [rows[i + 1], rows[i]] = [rows[i], rows[i + 1]];
                entry.el.nextElementSibling.after(entry.el);
            }, "ew-button ew-arrow");
            const remove = button("Remove", () => {
                const i = rows.indexOf(entry);
                if (i !== -1) rows.splice(i, 1);
                entry.el.remove();
            });
            entry.el = node("div", {class: "ew-data-row"}, labelled("Type", typeSel), ouiWrap, hexWrap,
                node("div", {class: "ew-inline"}, up, down, remove));
            rows.push(entry);
            wrap.append(entry.el);
        };
        for (const seed of initial.descriptors || []) addRow(seed);
        el.append(group, button("+ Add InfoFrame", () => addRow(null)));
        return {el, read: () => {
            const count = numeric(extraVsifs, true, labels.additional_vsifs);
            if (count < 0 || count > 255) invalid(extraVsifs, "Additional vendor InfoFrames must be 0–255.");
            const descriptors = rows.map(entry => {
                const code = Number(entry.typeSel.value);
                if (code !== 1) return [code, null, ""];
                const oui = parseHexOui(entry.ouiInp, true);
                const hex = entry.hexInp.value.replace(/\s+/g, "");
                if (hex && (!/^(?:[\da-f]{2})+$/i.test(hex) || hex.length > 14)) {
                    invalid(entry.hexInp, "InfoFrame extra data must be up to 7 bytes (14 hex digits).");
                }
                return [code, oui, hex];
            });
            return {...fixed, additional_vsifs: count, descriptors};
        }};
    }

    function displayIdTimingForm(ctx) {
        const {operation, catalog, doc, ext, fixed = {}, current = {}} = ctx;
        const isCta7 = operation === "set_cta_type7";
        const type7 = isCta7 || ext?.decoded?.version_major === 2;
        const creating = Boolean(fixed.create);
        const el = node("div", {class: "ew-fields"});
        el.append(hint(isCta7 ? "CTA Type VII timings are progressive only with 1 kHz clock steps." : explain.set_displayid_timing));

        const num = (name, label, req = false, unit = "") => {
            const inp = node("input", {type: "text", inputMode: "numeric", autocomplete: "off",
                value: current[name] ?? "", placeholder: req ? "Required" : "Leave unchanged"});
            inp.dataset.field = name;
            if (unit) inp.dataset.unit = unit;
            return {el: labelled(label + (req ? " *" : ""), inp, tooltipKeyFor(name, operation)), control: inp};
        };
        const clk = num("pixel_clock_khz", "Pixel clock (kHz, step " + (type7 ? "1" : "10") + ")", creating, "kHz");
        const ha = num("h_active", "Width (pixels)", creating, "pixels");
        const hb = num("h_blank", "Horizontal blanking (pixels)", creating, "pixels");
        const hf = num("h_front_porch", "Horizontal front porch (pixels)", creating, "pixels");
        const hs = num("h_sync_width", "Horizontal sync width (pixels)", creating, "pixels");
        const hPol = choices([["true", "Positive (+)"], ["false", "Negative (−)"]],
            current.h_sync_positive == null ? "true" : String(current.h_sync_positive));
        hPol.dataset.field = "h_sync_positive";
        attachTooltip(hPol, "h_sync_polarity");
        const va = num("v_active", "Height (lines)", creating, "lines");
        const vb = num("v_blank", "Vertical blanking (lines)", creating, "lines");
        const vf = num("v_front_porch", "Vertical front porch (lines)", creating, "lines");
        const vs = num("v_sync_width", "Vertical sync width (lines)", creating, "lines");
        const vPol = choices([["true", "Positive (+)"], ["false", "Negative (−)"]],
            current.v_sync_positive == null ? "true" : String(current.v_sync_positive));
        vPol.dataset.field = "v_sync_positive";
        attachTooltip(vPol, "v_sync_polarity");

        const aspectChoices = [...pictureAspects.map((a, i) => [i, a]), [8, "Undefined"]];
        const aspect = choices([["", creating ? "Auto" : "Leave unchanged"], ...aspectChoices],
            current.aspect_code ?? "");
        aspect.dataset.field = "aspect_code";
        const stereo = choices([["", "Leave unchanged"], [0, "None"], [1, "Field-sequential"], [2, "3D supported"]],
            current.stereo ?? "");
        stereo.dataset.field = "stereo";

        // Inline timing calculator for CTA Type VII and DisplayID detailed timings.
        const calcW = node("input", {type: "text", inputMode: "numeric", value: current.h_active ?? 3840, placeholder: "Width"});
        const calcH = node("input", {type: "text", inputMode: "numeric", value: current.v_active ?? 2160, placeholder: "Height"});
        const calcHz = node("input", {type: "text", inputMode: "decimal", value: current.refresh_rate ? Number(current.refresh_rate.toFixed(3)) : 60, placeholder: "Hz"});
        const defaultCalcMethod = Object.hasOwn(catalog.timing_methods || {}, "auto") ? "auto" : "cvt-rb2";
        const calcMethod = groupedMethodSelect(catalog.timing_methods, defaultCalcMethod);
        const calcMsg = node("small", {class: "ew-hint", "aria-live": "polite"});
        const fillBtn = button("Calculate & fill timing", async () => {
            try {
                const snap = shell.workspace?.snapshot?.();
                const baseline = snap?.data?.edid_hex;
                if (!baseline) throw new Error("Load a display document before calculating timing.");
                const wVal = numeric(calcW, true, "Calculator width");
                const hVal = numeric(calcH, true, "Calculator height");
                const hzVal = numeric(calcHz, false, "Calculator refresh rate");
                const isInterlaced = !isCta7 && Boolean(interlacedSel && interlacedSel.value === "true");
                let previewOp;
                if (!isCta7) {
                    previewOp = {
                        type: "program_timing",
                        extension: ext.index,
                        params: {target: "displayid", width: wVal, height: hVal, refresh_hz: hzVal,
                            interlaced: isInterlaced, method: calcMethod.value},
                    };
                } else {
                    const did2Ext = (doc?.extensions || []).find(e => e.tag === 0x70 && e.decoded?.version_major === 2);
                    if (did2Ext) {
                        previewOp = {
                            type: "program_timing",
                            extension: did2Ext.index,
                            params: {target: "displayid", width: wVal, height: hVal, refresh_hz: hzVal,
                                interlaced: false, method: calcMethod.value},
                        };
                    } else {
                        previewOp = {
                            type: "program_timing",
                            params: {target: "auto", width: wVal, height: hVal, refresh_hz: hzVal,
                                interlaced: false, method: calcMethod.value},
                        };
                    }
                }
                calcMsg.textContent = "Calculating…";
                const t = await calculateTiming(previewOp, baseline);
                clk.control.value = String(t.pixel_clock_khz);
                ha.control.value = String(t.h_active);
                hb.control.value = String(t.h_blanking ?? t.h_blank);
                hf.control.value = String(t.h_front_porch);
                hs.control.value = String(t.h_sync_width);
                hPol.value = String(Boolean(t.h_sync_positive));
                va.control.value = String(t.frame_v_active ?? t.v_active);
                vb.control.value = String(t.frame_v_blanking ?? t.v_blank);
                vf.control.value = String(t.frame_v_front_porch ?? t.v_front_porch);
                vs.control.value = String(t.frame_v_sync_width ?? t.v_sync_width);
                vPol.value = String(Boolean(t.v_sync_positive));
                calcMsg.textContent = "Filled " + t.h_active + " × " + (t.frame_v_active ?? t.v_active) +
                    (isInterlaced ? "i @ " : "p @ ") + t.refresh_rate.toFixed(3) + " Hz.";
                summary.update();
            } catch (err) {
                calcMsg.textContent = err.message;
            }
        });
        const calcBox = node("fieldset", {class: "ew-checks ew-wide", role: "group"},
            node("legend", {}, "Timing calculator"),
            labelled("Width", calcW), labelled("Height", calcH), labelled("Refresh (Hz)", calcHz),
            labelled("Formula", calcMethod), fillBtn, calcMsg);
        el.append(calcBox);

        const summary = liveTimingSummary(() => ({
            hActive: Number(ha.control.value), vActive: Number(va.control.value),
            hBlank: Number(hb.control.value), vBlank: Number(vb.control.value),
            hFront: Number(hf.control.value), hSync: Number(hs.control.value),
            vFront: Number(vf.control.value), vSync: Number(vs.control.value),
            clockKhz: Number(clk.control.value), interlaced: interlacedSel ? interlacedSel.value === "true" : false,
        }));
        el.append(summary.el, clk.el, ha.el, hb.el, hf.el, hs.el, labelled("Horizontal sync polarity", hPol),
            va.el, vb.el, vf.el, vs.el, labelled("Vertical sync polarity", vPol),
            labelled("Aspect ratio", aspect), labelled("Stereo", stereo));

        let interlacedSel = null, prefSel = null, y420Sel = null, dscPass = null, allowUn = null;
        if (!isCta7) {
            interlacedSel = choices([["false", "Progressive"], ["true", "Interlaced"]],
                current.interlaced ? "true" : "false");
            interlacedSel.dataset.field = "interlaced";
            attachTooltip(interlacedSel, "interlaced");
            el.append(labelled("Scan mode", interlacedSel));
            prefSel = choices([["", "Leave unchanged"], ["true", "Yes"], ["false", "No"]],
                current.preferred == null ? "" : String(Boolean(current.preferred)));
            prefSel.dataset.field = "preferred";
            el.append(labelled("Preferred timing", prefSel));
        }
        if (type7) {
            y420Sel = choices([["", "Leave unchanged"], ["true", "Yes"], ["false", "No"]],
                current.ycbcr420 == null ? "" : String(Boolean(current.ycbcr420)));
            y420Sel.dataset.field = "ycbcr420";
            el.append(labelled("YCbCr 4:2:0 only", y420Sel));
            if (prefSel) {
                prefSel.addEventListener("change", () => { if (prefSel.value === "true" && y420Sel.value === "true") y420Sel.value = "false"; });
                y420Sel.addEventListener("change", () => { if (y420Sel.value === "true" && prefSel.value === "true") prefSel.value = "false"; });
                el.append(hint("Preferred (revision 0) and YCbCr 4:2:0 (revision 2) are mutually exclusive on Type VII timings."));
            }
        }
        if (isCta7) {
            dscPass = node("input", {type: "checkbox", checked: Boolean(current.dsc_passthrough)});
            dscPass.dataset.field = "dsc_passthrough";
            allowUn = node("input", {type: "checkbox"});
            allowUn.dataset.field = "allow_unassigned";
            el.append(cruDetails("Reserved / offline draft flags",
                node("label", {class: "ew-toggle"}, allowUn, labels.allow_unassigned),
                node("label", {class: "ew-toggle"}, dscPass, "DSC pass-through flag (reserved in CTA Type VII)")));
        }
        const refreshLabels = () => {
            const isI = interlacedSel?.value === "true";
            const suffix = isI ? " (full frame)" : "";
            va.el.querySelector("span").textContent = "Height (lines" + suffix + ")" + (creating ? " *" : "");
            vb.el.querySelector("span").textContent = "Vertical blanking (lines" + suffix + ")" + (creating ? " *" : "");
            summary.update();
        };
        for (const f of [clk, ha, hb, hf, hs, va, vb, vf, vs]) f.control.addEventListener("input", summary.update);
        interlacedSel?.addEventListener("change", refreshLabels);
        refreshLabels();

        return {el, read: () => {
            const params = {...fixed};
            const step = type7 ? 1 : 10;
            const fields = [
                ["pixel_clock_khz", clk, step, 16777216 * step],
                ["h_active", ha, 1, 65536], ["h_blank", hb, 2, 65536], ["h_front_porch", hf, 1, 32768], ["h_sync_width", hs, 1, 65535],
                ["v_active", va, 1, 65536], ["v_blank", vb, 2, 65536], ["v_front_porch", vf, 1, 32768], ["v_sync_width", vs, 1, 65535],
            ];
            for (const [key, f, lo, hi] of fields) {
                if (!f.control.value.trim()) {
                    if (creating) invalid(f.control, labelOf(key) + " is required.");
                    continue;
                }
                const n = numeric(f.control, true, labelOf(key));
                if (n < lo || n > hi || (key === "pixel_clock_khz" && n % step !== 0)) {
                    invalid(f.control, labelOf(key) + " must be " + lo + "–" + hi + (key === "pixel_clock_khz" && step > 1 ? " in " + step + " kHz steps." : "."));
                }
                if (creating || current[key] == null || n !== current[key]) params[key] = n;
            }
            const hPolVal = hPol.value === "true";
            if (creating || current.h_sync_positive == null || hPolVal !== Boolean(current.h_sync_positive)) {
                params.h_sync_positive = hPolVal;
            }
            const vPolVal = vPol.value === "true";
            if (creating || current.v_sync_positive == null || vPolVal !== Boolean(current.v_sync_positive)) {
                params.v_sync_positive = vPolVal;
            }
            if (!isCta7) {
                const intVal = interlacedSel.value === "true";
                if (creating || current.interlaced == null || intVal !== Boolean(current.interlaced)) {
                    params.interlaced = intVal;
                }
            }
            if (aspect.value !== "") {
                const aspectVal = Number(aspect.value);
                if (creating || current.aspect_code == null || aspectVal !== current.aspect_code) {
                    params.aspect_code = aspectVal;
                }
            }
            if (stereo.value !== "") {
                const stereoVal = Number(stereo.value);
                if (creating || current.stereo == null || stereoVal !== current.stereo) {
                    params.stereo = stereoVal;
                }
            }
            if (prefSel?.value) {
                const prefVal = prefSel.value === "true";
                if (creating || current.preferred == null || prefVal !== Boolean(current.preferred)) {
                    params.preferred = prefVal;
                }
            }
            if (y420Sel?.value) {
                const y420Val = y420Sel.value === "true";
                if (creating || current.ycbcr420 == null || y420Val !== Boolean(current.ycbcr420)) {
                    params.ycbcr420 = y420Val;
                }
            }
            if (params.preferred && params.ycbcr420) invalid(y420Sel, "Choose either Preferred or YCbCr 4:2:0, not both.");
            if (isCta7 && dscPass.checked && (creating || !current.dsc_passthrough)) {
                if (!allowUn.checked) invalid(allowUn, "Enable offline draft flag to set reserved DSC pass-through on CTA Type VII.");
                params.dsc_passthrough = true;
                params.allow_unassigned = true;
            }
            return params;
        }};
    }

    function displayIdCompactTimingForm(ctx) {
        const {fixed = {}, current = {}} = ctx;
        const type2 = Number(fixed.timing_type ?? 2) === 2;
        const creating = Boolean(fixed.create);
        const hStep = type2 ? 8 : 1;
        const clkStep = type2 ? 10 : 1;
        const el = node("div", {class: "ew-fields"});
        el.append(hint(type2 ?
            "DisplayID Type II compact timing: 8-pixel horizontal steps and 10 kHz pixel clock steps." :
            "DisplayID Type VI compact timing: 1-pixel horizontal steps, 1 kHz clock steps, optional image height and aspect ratio."));
        const num = (name, label, req = false) => {
            const inp = node("input", {type: "text", inputMode: "numeric", value: current[name] ?? "", placeholder: req ? "Required" : "Leave unchanged"});
            inp.dataset.field = name;
            return {el: labelled(label + (req ? " *" : ""), inp, tooltipKeyFor(name, "set_displayid_compact_timing")), control: inp};
        };
        const clk = num("pixel_clock_khz", "Pixel clock (kHz, step " + clkStep + ")", creating);
        const ha = num("h_active", "Width (pixels, step " + hStep + ")", creating);
        const hb = num("h_blank", "H blanking (pixels, step " + hStep + ")", creating);
        const hf = num("h_front_porch", "H front porch (pixels, step " + hStep + ")", creating);
        const hs = num("h_sync_width", "H sync width (pixels, step " + hStep + ")", creating);
        const hPol = choices([["true", "Positive (+)"], ["false", "Negative (−)"]], current.h_sync_positive == null ? "true" : String(current.h_sync_positive));
        const va = num("v_active", "Height (lines)", creating);
        const vb = num("v_blank", "V blanking (lines)", creating);
        const vf = num("v_front_porch", "V front porch (lines)", creating);
        const vs = num("v_sync_width", "V sync width (lines)", creating);
        const vPol = choices([["true", "Positive (+)"], ["false", "Negative (−)"]], current.v_sync_positive == null ? "true" : String(current.v_sync_positive));
        const interlaced = choices([["false", "Progressive"], ["true", "Interlaced"]], current.interlaced ? "true" : "false");
        const pref = choices([["", "Leave unchanged"], ["true", "Yes"], ["false", "No"]], current.preferred == null ? "" : String(Boolean(current.preferred)));
        const stereo = choices([["", "Leave unchanged"], [0, "None"], [1, "Field-sequential"], [2, "3D supported"]], current.stereo ?? "");

        const summary = liveTimingSummary(() => ({
            hActive: Number(ha.control.value), vActive: Number(va.control.value),
            hBlank: Number(hb.control.value), vBlank: Number(vb.control.value),
            hFront: Number(hf.control.value), hSync: Number(hs.control.value),
            vFront: Number(vf.control.value), vSync: Number(vs.control.value),
            clockKhz: Number(clk.control.value), interlaced: interlaced.value === "true",
        }));
        el.append(summary.el, clk.el, ha.el, hb.el, hf.el, hs.el, labelled("Horizontal sync polarity", hPol),
            va.el, vb.el, vf.el, vs.el, labelled("Vertical sync polarity", vPol),
            labelled("Scan mode", interlaced), labelled("Preferred timing", pref), labelled("Stereo", stereo));

        let imgSize, imgAspect;
        if (!type2) {
            imgSize = num("image_size_mm", "Vertical image height (mm, 0 clears)", false);
            const arInp = node("input", {type: "text", inputMode: "decimal", value: current.aspect_ratio ?? "", placeholder: "Step 3/256 (≈0.0117)"});
            arInp.dataset.field = "aspect_ratio";
            imgAspect = {el: labelled("Image aspect ratio", arInp), control: arInp};
            el.append(imgSize.el, imgAspect.el);
        }
        for (const f of [clk, ha, hb, hf, hs, va, vb, vf, vs]) f.control.addEventListener("input", summary.update);
        interlaced.addEventListener("change", summary.update);
        summary.update();

        return {el, read: () => {
            const params = {...fixed};
            const defs = type2 ? [
                ["pixel_clock_khz", clk, 10, 167772160, 10],
                ["h_active", ha, 8, 4096, 8], ["h_blank", hb, 8, 1024, 8], ["h_front_porch", hf, 8, 128, 8], ["h_sync_width", hs, 8, 128, 8],
                ["v_active", va, 1, 4096, 1], ["v_blank", vb, 1, 256, 1], ["v_front_porch", vf, 1, 16, 1], ["v_sync_width", vs, 1, 16, 1],
            ] : [
                ["pixel_clock_khz", clk, 1, 4194304, 1],
                ["h_active", ha, 1, 16384, 1], ["h_blank", hb, 1, 4096, 1], ["h_front_porch", hf, 1, 4096, 1], ["h_sync_width", hs, 1, 256, 1],
                ["v_active", va, 1, 16384, 1], ["v_blank", vb, 1, 256, 1], ["v_front_porch", vf, 1, 256, 1], ["v_sync_width", vs, 1, 16, 1],
            ];
            for (const [key, f, lo, hi, step] of defs) {
                if (!f.control.value.trim()) {
                    if (creating) invalid(f.control, labelOf(key) + " is required.");
                    continue;
                }
                const n = numeric(f.control, true, labelOf(key));
                if (n < lo || n > hi || n % step !== 0) {
                    invalid(f.control, labelOf(key) + " must be " + lo + "–" + hi + (step > 1 ? " in steps of " + step : "") + ".");
                }
                params[key] = n;
            }
            params.h_sync_positive = hPol.value === "true";
            params.v_sync_positive = vPol.value === "true";
            params.interlaced = interlaced.value === "true";
            if (pref.value !== "") params.preferred = pref.value === "true";
            if (stereo.value !== "") params.stereo = Number(stereo.value);
            if (!type2) {
                if (imgSize.control.value.trim()) params.image_size_mm = numeric(imgSize.control, true, "Image height (mm)");
                if (imgAspect.control.value.trim()) params.aspect_ratio = numeric(imgAspect.control, false, "Image aspect ratio");
            }
            return params;
        }};
    }

    function displayIdInterfaceForm(ctx) {
        const {ext, fixed = {}, current = {}, initial = {}} = ctx;
        const v2 = ext?.decoded?.version_major === 2;
        const creating = Boolean(fixed.create);
        const el = node("div", {class: "ew-fields"});
        el.append(hint(v2 ?
            "Select supported bit depths, audio rates, color spaces, and EOTFs for DisplayID 2.x." :
            "Select interface type, link count, version, and supported bit depths for DisplayID 1.x."));

        const rgb = checkGroup("RGB bit depths (bpc)", [6, 8, 10, 12, 14, 16].map(n => [n, n + " bpc"]), initial.rgb || current.rgb || []);
        const y444 = checkGroup("YCbCr 4:4:4 bit depths (bpc)", [6, 8, 10, 12, 14, 16].map(n => [n, n + " bpc"]), initial.ycbcr444 || current.ycbcr444 || []);
        const y422 = checkGroup("YCbCr 4:2:2 bit depths (bpc)", [8, 10, 12, 14, 16].map(n => [n, n + " bpc"]), initial.ycbcr422 || current.ycbcr422 || []);
        el.append(rgb.el, y444.el, y422.el);

        if (v2) {
            const y420 = checkGroup("YCbCr 4:2:0 bit depths (bpc)", [8, 10, 12, 14, 16].map(n => [n, n + " bpc"]), initial.ycbcr420 || current.ycbcr420 || []);
            const min420 = node("input", {type: "text", inputMode: "numeric", value: current.minimum_420_khz ?? "", placeholder: "Multiple of 74250 kHz"});
            min420.dataset.field = "minimum_420_khz";
            const aFlags = Number(current.audio_flags ?? 0);
            const audioGrp = checkGroup("Audio sample rates (bits 7–5)", [[128, "32 kHz"], [64, "44.1 kHz"], [32, "48 kHz"]],
                [128, 64, 32].filter(bit => aFlags & bit));
            const ceNames = ["sRGB", "BT.601", "BT.709 / BT.1886", "Adobe RGB", "DCI-P3", "BT.2020", "BT.2020 / PQ"];
            const ceFlags = Number(current.color_eotf_flags ?? 0);
            const ceGrp = checkGroup("Standard color & EOTF flags", ceNames.map((n, i) => [1 << i, n]),
                ceNames.map((_, i) => 1 << i).filter(bit => ceFlags & bit));

            const spaces = ["Interface default", "sRGB", "BT.601", "BT.709", "Adobe RGB", "DCI-P3", "BT.2020", "Custom"];
            const eotfs = ["Interface default", "sRGB", "BT.601", "BT.1886", "Adobe RGB", "DCI-P3", "BT.2020", "Native gamma", "PQ", "HLG", "Custom"];
            const comboRows = [];
            const comboWrap = node("div", {class: "ew-list-rows"});
            const comboGroup = node("fieldset", {class: "ew-list ew-wide", role: "group"},
                node("legend", {}, "Additional color space / EOTF combinations (max 7)"), comboWrap);
            const addCombo = code => {
                const sp = choices(spaces.map((n, i) => [i, n]), code != null ? (code >> 4) : 6);
                sp.setAttribute("aria-label", "Color space");
                const eo = choices(eotfs.map((n, i) => [i, n]), code != null ? (code & 15) : 8);
                eo.setAttribute("aria-label", "EOTF");
                const entry = {el: null, sp, eo};
                const rm = button("Remove", () => {
                    const i = comboRows.indexOf(entry);
                    if (i !== -1) comboRows.splice(i, 1);
                    entry.el.remove();
                    addComboBtn.disabled = comboRows.length >= 7;
                });
                entry.el = node("div", {class: "ew-data-row"}, labelled("Color space", sp), labelled("EOTF", eo), rm);
                comboRows.push(entry);
                comboWrap.append(entry.el);
                addComboBtn.disabled = comboRows.length >= 7;
            };
            const addComboBtn = button("+ Add combination", () => addCombo(null));
            for (const c of initial.color_combinations || current.color_combinations || []) addCombo(c);
            comboGroup.append(addComboBtn);
            el.append(y420.el, labelled(labels.minimum_420_khz, min420), audioGrp.el, ceGrp.el, comboGroup);

            return {el, read: () => {
                const params = {...fixed, rgb: rgb.read(), ycbcr444: y444.read(), ycbcr422: y422.read(), ycbcr420: y420.read()};
                if (min420.value.trim()) {
                    const k = numeric(min420, true, labels.minimum_420_khz);
                    if (k < 0 || k > 74250 * 255 || k % 74250 !== 0) {
                        invalid(min420, "4:2:0 threshold must be a multiple of 74250 kHz (74.25 MHz steps).");
                    }
                    if (k > 0 && !params.ycbcr420.length) invalid(y420.controls[0].input, "Select at least one YCbCr 4:2:0 bit depth before setting a 4:2:0 threshold.");
                    params.minimum_420_khz = k;
                }
                params.audio_flags = audioGrp.read().reduce((m, b) => m | b, 0);
                params.color_eotf_flags = ceGrp.read().reduce((m, b) => m | b, 0);
                const combos = comboRows.map(r => (Number(r.sp.value) << 4) | Number(r.eo.value));
                if (new Set(combos).size !== combos.length) invalid(comboRows[0].sp, "Duplicate color space / EOTF combination.");
                params.color_combinations = combos;
                return params;
            }};
        }

        const ifCode = choices([["", creating ? "Choose…" : "Leave unchanged"], ...["Analog","LVDS","TMDS","RSDS","DVI-D","DVI-I analog",
            "DVI-I digital","HDMI-A","HDMI-B","MDDI","DisplayPort","Proprietary digital"].map((n, i) => [i, n])],
            current.interface_code ?? "");
        const links = node("input", {type: "text", inputMode: "numeric", value: current.links ?? "", placeholder: creating ? "Required (0–15 or 0–2 analog)" : "0–15"});
        const ifVer = node("input", {type: "text", value: current.interface_version ?? "", placeholder: "e.g. 1.4"});
        const prot = choices([["", "Leave unchanged"], [0, "None"], [1, "Code 1 (HDCP / protection)"], [2, "Code 2"], [3, "Code 3"]], current.protection ?? "");
        const protVer = node("input", {type: "text", value: current.protection_version ?? "", placeholder: "e.g. 2.2"});
        const spread = choices([["", "Leave unchanged"], [0, "None"], [1, "Down spread"], [2, "Center spread"]], current.spread ?? "");
        const spreadPct = node("input", {type: "text", inputMode: "decimal", value: current.spread_percent ?? "", placeholder: "0.1–1.5 step 0.1"});
        const lvds = node("input", {type: "text", inputMode: "numeric", value: current.lvds_flags ?? "", placeholder: "0–31 (LVDS only)"});
        const sig = node("input", {type: "text", inputMode: "numeric", value: current.signal_flags ?? "", placeholder: "0–7 (LVDS / proprietary)"});
        el.append(labelled("Interface type" + (creating ? " *" : ""), ifCode), labelled("Links / analog subtype" + (creating ? " *" : ""), links),
            labelled("Interface version (major.minor)" + (creating ? " *" : ""), ifVer),
            labelled("Content protection", prot), labelled("Protection version (major.minor)", protVer),
            labelled("Spread spectrum", spread), labelled("Spread percent (%)", spreadPct),
            labelled("LVDS flags (0–31)", lvds), labelled("Signal flags (0–7)", sig));
        return {el, read: () => {
            const params = {...fixed, rgb: rgb.read(), ycbcr444: y444.read(), ycbcr422: y422.read()};
            if (ifCode.value !== "") params.interface_code = Number(ifCode.value);
            else if (creating) invalid(ifCode, "Interface type is required.");
            if (links.value.trim()) params.links = numeric(links, true, "Links / analog subtype");
            else if (creating) invalid(links, "Links / analog subtype is required.");
            if (ifVer.value.trim()) {
                if (!/^\d{1,2}\.\d{1,2}$/.test(ifVer.value.trim())) invalid(ifVer, "Interface version must be formatted as major.minor (e.g. 1.4).");
                params.interface_version = ifVer.value.trim();
            } else if (creating) invalid(ifVer, "Interface version is required (e.g. 1.4).");
            if (prot.value !== "") params.protection = Number(prot.value);
            if (protVer.value.trim()) {
                if (!/^\d{1,2}\.\d{1,2}$/.test(protVer.value.trim())) invalid(protVer, "Protection version must be formatted as major.minor (e.g. 2.2).");
                params.protection_version = protVer.value.trim();
            }
            if (spread.value !== "") params.spread = Number(spread.value);
            if (spreadPct.value.trim()) {
                const sp = numeric(spreadPct, false, "Spread percent");
                if (sp < 0 || sp > 1.5) invalid(spreadPct, "Spread percent must be 0.0–1.5 in steps of 0.1.");
                params.spread_percent = sp;
            }
            if (lvds.value.trim()) params.lvds_flags = numeric(lvds, true, "LVDS flags");
            if (sig.value.trim()) params.signal_flags = numeric(sig, true, "Signal flags");
            return params;
        }};
    }

    function displayDeviceForm(ctx) {
        const {fixed = {}, current = {}, initial = {}} = ctx;
        const creating = !fixed.record_index && Object.keys(current).length === 0;
        const el = node("div", {class: "ew-fields"});
        el.append(hint(explain.set_display_device));
        const num = (name, label, req = false, integer = true) => {
            const inp = node("input", {type: "text", inputMode: integer ? "numeric" : "decimal", autocomplete: "off",
                placeholder: req ? "Required" : (current[name] != null ? "Current " + current[name] : "Leave unchanged")});
            inp.dataset.field = name;
            return {el: labelled(label + (req ? " *" : ""), inp), control: inp,
                read: () => {
                    if (!inp.value.trim()) { if (req) invalid(inp, label + " is required."); return undefined; }
                    return numeric(inp, integer, label);
                }};
        };
        const sel = (name, label, opts, req = false) => {
            const s = choices([["", req ? "Choose…" : "Leave unchanged"], ...opts], "");
            s.dataset.field = name;
            return {el: labelled(label + (req ? " *" : ""), s), control: s,
                read: () => {
                    if (s.value === "") { if (req) invalid(s, label + " is required."); return undefined; }
                    return Number(s.value);
                }};
        };
        const boolSel = (name, label) => {
            const s = choices([["", current[name] == null ? "Leave unchanged" : "Current " + (current[name] ? "Yes" : "No")], ["true", "Yes"], ["false", "No"]], "");
            s.dataset.field = name;
            return {el: labelled(label, s), control: s, read: () => s.value === "" ? undefined : s.value === "true"};
        };
        const rangeOpts = (n, prefix = "Code ") => Array.from({length: n + 1}, (_, i) => [i, prefix + i]);
        const bitDepthOpts = Array.from({length: 16}, (_, i) => [i + 1, (i + 1) + " bpc"]);

        const parts = {
            interface_type: sel("interface_type", "Interface type", rangeOpts(12, "Type "), creating),
            interface_value: num("interface_value", "Lanes / analog subtype (0–15)", creating),
            interface_version: num("interface_version", "Interface version (0–15)"),
            interface_release: num("interface_release", "Interface release (0–15)"),
            content_protection: sel("content_protection", "Content protection", rangeOpts(3), false),
            min_clock_mhz: num("min_clock_mhz", "Min interface clock (MHz, 0–63)"),
            max_clock_mhz: num("max_clock_mhz", "Max interface clock (MHz, 0–1023)"),
            native_width_code: num("native_width_code", "Native width code (0–65535)", creating),
            native_height_code: num("native_height_code", "Native height code (0–65535)", creating),
            aspect_ratio: num("aspect_ratio", "Aspect ratio (1.00–3.55)", creating, false),
            orientation: sel("orientation", "Orientation", rangeOpts(3)),
            rotation: sel("rotation", "Rotation", rangeOpts(3)),
            zero_pixel: sel("zero_pixel", "Zero pixel origin", rangeOpts(3)),
            scan_direction: sel("scan_direction", "Scan direction", rangeOpts(2)),
            subpixel_layout: sel("subpixel_layout", "Subpixel layout", rangeOpts(12, "Layout ")),
            horizontal_pitch_mm: num("horizontal_pitch_mm", "Horizontal pitch (mm, 0–2.55)", false, false),
            vertical_pitch_mm: num("vertical_pitch_mm", "Vertical pitch (mm, 0–2.55)", false, false),
            dithering: sel("dithering", "Dithering", rangeOpts(3)),
            direct_drive: boolSel("direct_drive", "Direct drive"),
            overdrive_not_recommended: boolSel("overdrive_not_recommended", "Overdrive not recommended"),
            deinterlacing: boolSel("deinterlacing", "Deinterlacing supported"),
            audio_supported: boolSel("audio_supported", "Audio supported"),
            separate_audio_inputs: boolSel("separate_audio_inputs", "Separate audio inputs"),
            audio_input_override: boolSel("audio_input_override", "Audio input override"),
            audio_delay_ms: num("audio_delay_ms", "Audio delay (−254 to 254 ms, even)"),
            frame_rate_conversion: sel("frame_rate_conversion", "Frame rate conversion", rangeOpts(3)),
            frame_rate_range_hz: num("frame_rate_range_hz", "Frame rate range (Hz, 0–63)"),
            nominal_rate_hz: num("nominal_rate_hz", "Nominal rate (Hz, 0–255)"),
            interface_bit_depth: sel("interface_bit_depth", "Interface bit depth", bitDepthOpts, creating),
            display_bit_depth: sel("display_bit_depth", "Display panel bit depth", bitDepthOpts, creating),
            white_to_black: boolSel("white_to_black", "White-to-black response time"),
            response_time_ms: num("response_time_ms", "Response time (ms, 0–127)"),
            overscan_horizontal_percent: num("overscan_horizontal_percent", "Horizontal overscan (%, 0–15)"),
            overscan_vertical_percent: num("overscan_vertical_percent", "Vertical overscan (%, 0–15)"),
        };
        const delayUnsp = node("input", {type: "checkbox"});
        delayUnsp.dataset.field = "audio_delay_unspecified";
        delayUnsp.addEventListener("change", () => {
            parts.audio_delay_ms.control.disabled = delayUnsp.checked;
            if (delayUnsp.checked) parts.audio_delay_ms.control.value = "";
        });
        for (const p of Object.values(parts)) el.append(p.el);
        parts.audio_delay_ms.el.after(node("label", {class: "ew-toggle"}, delayUnsp, "Audio delay unspecified"));

        const primRows = [];
        const primWrap = node("div", {class: "ew-list-rows"});
        const primGroup = node("fieldset", {class: "ew-list ew-wide", role: "group"},
            node("legend", {}, "Additional primaries (0–3 CIE x, y pairs)"), primWrap);
        const addPrim = pair => {
            const x = node("input", {type: "text", inputMode: "decimal", value: pair?.[0] ?? "", placeholder: "x (0–1)"});
            const y = node("input", {type: "text", inputMode: "decimal", value: pair?.[1] ?? "", placeholder: "y (0–1)"});
            const entry = {el: null, x, y};
            const rm = button("Remove", () => {
                const i = primRows.indexOf(entry);
                if (i !== -1) primRows.splice(i, 1);
                entry.el.remove();
                addPrimBtn.disabled = primRows.length >= 3;
            });
            entry.el = node("div", {class: "ew-data-row"}, labelled("x", x), labelled("y", y), rm);
            primRows.push(entry);
            primWrap.append(entry.el);
            addPrimBtn.disabled = primRows.length >= 3;
        };
        const addPrimBtn = button("+ Add primary", () => addPrim(null));
        for (const pair of initial.additional_primaries || []) addPrim(pair);
        primGroup.append(addPrimBtn);
        el.append(primGroup);

        return {el, read: () => {
            const params = {...fixed};
            for (const [key, p] of Object.entries(parts)) {
                if (key === "audio_delay_ms" && delayUnsp.checked) continue;
                const val = p.read();
                if (val !== undefined) params[key] = val;
            }
            if (delayUnsp.checked) params.audio_delay_unspecified = true;
            if (params.audio_delay_ms !== undefined && (params.audio_delay_ms < -254 || params.audio_delay_ms > 254 || params.audio_delay_ms % 2 !== 0)) {
                invalid(parts.audio_delay_ms.control, "Audio delay must be an even number from −254 to 254 ms.");
            }
            if (params.min_clock_mhz !== undefined && params.max_clock_mhz !== undefined && params.min_clock_mhz > params.max_clock_mhz) {
                invalid(parts.min_clock_mhz.control, "Minimum clock must not exceed maximum clock.");
            }
            if (primRows.length || (initial.additional_primaries || []).length) {
                params.additional_primaries = primRows.map((r, i) => {
                    const x = numeric(r.x, false, "Primary " + (i + 1) + " x");
                    const y = numeric(r.y, false, "Primary " + (i + 1) + " y");
                    if (x < 0 || x > 1) invalid(r.x, "Primary x coordinate must be between 0 and 1.");
                    if (y < 0 || y > 1) invalid(r.y, "Primary y coordinate must be between 0 and 1.");
                    return [x, y];
                });
            }
            return params;
        }};
    }

    // Contract 5-B composite builders attached to window.EDIDWIZ.
    const HF_FEATURE_GROUPS = [
        ["SCDC & scrambling", ["scdc_present", "rr_capable", "cable_status", "color_content_bpc", "scramble_low_rates"]],
        ["UHD, 4:2:0 deep color & 3D", ["uhd_vic", "dc_420_30bit", "dc_420_36bit", "dc_420_48bit", "independent_view", "dual_view", "osd_disparity"]],
        ["Latency, VRR & QMS flags", ["allm", "fapa", "fapa_end_extended", "fva", "m_delta", "cinema_vrr", "negative_mvrr", "qms", "qms_tfr_min", "qms_tfr_max"]],
    ];
    const DSC_FLAG_KEYS = ["dsc_native_420", "dsc_all_bpp", "dsc_10bpc", "dsc_12bpc", "dsc_16bpc"];
    function buildHdmiForumForm(ctx = {}) {
        const catalog = ctx.catalog || {};
        const d = ctx.current || ctx.decoded || ctx.record?.decoded || {};
        const rec = ctx.fixed?.record_index != null ? {record_index: ctx.fixed.record_index} : {};
        const frlList = catalog.frl_gbps || [0, 9, 18, 24, 32, 40, 48, 64, 80, 96];
        const sliceList = catalog.dsc_slices || [[0, 0], [1, 340], [2, 340], [4, 340], [8, 340], [8, 400], [12, 400], [16, 400]];

        const el = node("div", {class: "ew-fields"});
        el.append(hint("Edit HDMI Forum link rate, TMDS character rate, VRR window, DSC 1.2a, and feature flags. Only changed settings are emitted."));

        const oldFrl = Number(d.max_frl_rate ?? 0);
        const frlSel = choices(frlList.map((v, i) => [i, i ? v + " Gbit/s · FRL " + i : "No FRL (0)"]), oldFrl);
        frlSel.dataset.field = "max_frl_rate";
        attachTooltip(frlSel, "new_frl_rate");

        const oldTmds = Number(d.max_tmds_character_rate_mhz ?? d.rate_mhz ?? 0);
        const tmdsInp = node("input", {type: "text", inputMode: "numeric", autocomplete: "off", value: String(oldTmds)});
        tmdsInp.dataset.field = "max_tmds_character_rate_mhz";
        tmdsInp.dataset.unit = "MHz";
        attachTooltip(tmdsInp, "max_tmds_char_rate");
        const tmdsWrap = labelled("Max TMDS character rate (0 or 345–600 MHz, step 5)", tmdsInp, "max_tmds_char_rate");
        tmdsWrap.append(node("div", {class: "ew-inline"},
            button("600 MHz", () => { tmdsInp.value = "600"; syncWarnings(); }),
            button("Clear (0)", () => { tmdsInp.value = "0"; syncWarnings(); })));
        el.append(labelled("Max FRL rate", frlSel, "new_frl_rate"), tmdsWrap);

        const flagBoxes = {};
        for (const [heading, keys] of HF_FEATURE_GROUPS) {
            const group = node("fieldset", {class: "ew-checks ew-wide", role: "group"}, node("legend", {}, heading));
            for (const key of keys) {
                const cb = node("input", {type: "checkbox", checked: Boolean(d[key])});
                cb.dataset.field = key;
                attachTooltip(cb, key);
                flagBoxes[key] = cb;
                group.append(node("label", {}, cb, labelOf(key)));
            }
            el.append(group);
        }

        // VRR section with explicit clearing warning and confirmation.
        const oldVrrMin = Number(d.vrr_min_hz ?? 0);
        const oldVrrMax = Number(d.vrr_max_hz ?? 0);
        const vrrMin = node("input", {type: "text", inputMode: "numeric", autocomplete: "off", value: String(oldVrrMin)});
        vrrMin.dataset.field = "vrr_min_hz";
        vrrMin.dataset.unit = "Hz";
        attachTooltip(vrrMin, "vrr_min");
        const vrrMax = node("input", {type: "text", inputMode: "numeric", autocomplete: "off", value: String(oldVrrMax)});
        vrrMax.dataset.field = "vrr_max_hz";
        vrrMax.dataset.unit = "Hz";
        attachTooltip(vrrMax, "vrr_max");
        const rangeOnly = node("input", {type: "checkbox"});
        rangeOnly.dataset.field = "range_only";
        const vrrConfirm = node("input", {type: "checkbox"});
        const vrrWarn = node("div", {class: "workspace-warning ew-wide", role: "alert", hidden: true},
            node("p", {}, "Turning HDMI VRR off (0 / 0 Hz) also clears CinemaVRR, Negative M VRR, QMS, QMS TFR Min, and QMS TFR Max unless 'Keep VRR feature flags' is checked."),
            node("label", {class: "ew-toggle"}, vrrConfirm, "I understand active VRR feature flags will be cleared"));
        const vrrGroup = node("fieldset", {class: "ew-checks ew-wide", role: "group"},
            node("legend", {}, "Variable refresh rate (VRR)"),
            labelled("VRR Min (0 or 1–48 Hz)", vrrMin, "vrr_min"),
            labelled("VRR Max (0 or 100–1023 Hz)", vrrMax, "vrr_max"),
            node("label", {class: "ew-toggle"}, rangeOnly, labels.range_only),
            hint("Set both to 0 to disable VRR. With VRR Min 1–48 Hz, VRR Max 0 follows the active video mode."),
            vrrWarn);
        el.append(vrrGroup);

        // DSC 1.2a section with short-record awareness (C2.9) and disable confirmation (C2.3).
        const oldDsc = Boolean(d.dsc_1p2);
        const oldSlices = d.dsc_max_slices_code == null ? "" : String(d.dsc_max_slices_code);
        const oldChunk = d.dsc_max_chunk_kib == null ? "" : String(d.dsc_max_chunk_kib);
        const oldDscFrl = Number(d.dsc_frl_rate ?? 0);
        const dscToggle = node("input", {type: "checkbox", checked: oldDsc});
        dscToggle.dataset.field = "dsc_1p2";
        attachTooltip(dscToggle, "dsc_1p2");
        const keepDsc = node("input", {type: "checkbox"});
        keepDsc.dataset.field = "keep_dsc_fields";
        const dscConfirm = node("input", {type: "checkbox"});
        const dscWarn = node("div", {class: "workspace-warning ew-wide", role: "alert", hidden: true},
            node("p", {}, "Turning off DSC 1.2a clears its format flags, DSC FRL rate, slice count, and chunk size unless 'Keep DSC fields' is checked. QMS and the main link rate stay unchanged."),
            node("label", {class: "ew-toggle"}, dscConfirm, "I understand DSC 1.2a fields will be cleared"));
        const dscFrlSel = choices(frlList.map((v, i) => [i, i ? v + " Gbit/s · FRL " + i : "No FRL (0)"]), oldDscFrl);
        dscFrlSel.dataset.field = "dsc_frl_rate";
        attachTooltip(dscFrlSel, "dsc_frl_rate");
        const sliceOpts = [
            ["", "Absent (keep short record unchanged)"],
            ...sliceList.map(([s, mhz], i) => [i, i ? s + " slices at " + mhz + " MHz · code " + i : "Unspecified (0)"]),
        ];
        const slicesSel = choices(sliceOpts, oldSlices);
        slicesSel.dataset.field = "dsc_max_slices";
        attachTooltip(slicesSel, "dsc_max_slices");
        const chunkInp = node("input", {type: "text", inputMode: "numeric", autocomplete: "off",
            value: oldChunk, placeholder: oldChunk === "" ? "Absent" : "1–64 KiB (0 = reset)"});
        chunkInp.dataset.field = "dsc_max_chunk_kb";
        chunkInp.dataset.unit = "KiB";
        attachTooltip(chunkInp, "dsc_max_chunk");
        const chunkWrap = labelled("DSC max chunk (1–64 KiB; 0 resets existing byte)", chunkInp, "dsc_max_chunk");
        chunkWrap.append(node("small", {}, "Leave blank to keep absent/unchanged. Entering 0 resets an existing code (1 KiB with DSC on) and leaves a missing byte absent."));
        const dscFlagsBox = node("div", {class: "ew-checks"});
        for (const key of DSC_FLAG_KEYS) {
            const cb = node("input", {type: "checkbox", checked: Boolean(d[key])});
            cb.dataset.field = key;
            attachTooltip(cb, key);
            flagBoxes[key] = cb;
            dscFlagsBox.append(node("label", {}, cb, labelOf(key)));
        }
        const dscGroup = node("fieldset", {class: "ew-checks ew-wide", role: "group"},
            node("legend", {}, "Display Stream Compression (DSC 1.2a)"),
            node("label", {class: "ew-toggle"}, dscToggle, "Enable DSC 1.2a"),
            node("label", {class: "ew-toggle"}, keepDsc, labels.keep_dsc_fields),
            dscWarn, dscFlagsBox,
            labelled("DSC max FRL rate", dscFrlSel, "dsc_frl_rate"),
            labelled("DSC max slices", slicesSel, "dsc_max_slices"),
            chunkWrap);
        el.append(dscGroup);

        const allowUnassigned = node("input", {type: "checkbox"});
        allowUnassigned.dataset.field = "allow_unassigned";
        const cruPack = node("input", {type: "checkbox"});
        cruPack.dataset.field = "cru_packing";
        el.append(cruDetails("Compatibility / offline draft options",
            node("label", {class: "ew-toggle"}, allowUnassigned, labels.allow_unassigned),
            node("label", {class: "ew-toggle"}, cruPack, labels.cru_packing)));

        const liveWarn = node("p", {class: "workspace-warning ew-wide", role: "status", hidden: true});
        el.append(liveWarn);

        const syncWarnings = () => {
            const clearingVrr = oldVrrMin > 0 && vrrMin.value.trim() === "0" && vrrMax.value.trim() === "0" && !rangeOnly.checked;
            vrrWarn.hidden = !clearingVrr;
            if (!clearingVrr) vrrConfirm.checked = false;
            const clearingDsc = oldDsc && !dscToggle.checked && !keepDsc.checked;
            dscWarn.hidden = !clearingDsc;
            if (!clearingDsc) dscConfirm.checked = false;
            const disableDscInputs = !dscToggle.checked && !keepDsc.checked;
            for (const key of DSC_FLAG_KEYS) flagBoxes[key].disabled = disableDscInputs;
            dscFrlSel.disabled = slicesSel.disabled = chunkInp.disabled = disableDscInputs;
            const warnings = [];
            const frlVal = Number(frlSel.value);
            const tmdsVal = Number(tmdsInp.value);
            const dscFrlVal = Number(dscFrlSel.value);
            if (!flagBoxes.scdc_present.checked && (frlVal > 0 || tmdsVal > 340 || flagBoxes.rr_capable.checked || flagBoxes.scramble_low_rates.checked)) {
                warnings.push("Enable 'SCDC present' when using FRL, TMDS > 340 MHz, read requests, or low-rate scrambling.");
            }
            if (dscToggle.checked && (!frlVal || !dscFrlVal || !slicesSel.value || slicesSel.value === "0")) {
                warnings.push("Checked export with DSC 1.2a on requires nonzero FRL, DSC FRL, and slice count.");
            }
            if (!disableDscInputs && dscFrlVal > frlVal) {
                warnings.push("DSC FRL rate cannot exceed the main FRL rate for checked export.");
            }
            liveWarn.hidden = !warnings.length;
            liveWarn.textContent = warnings.join(" ");
        };
        el.addEventListener("input", syncWarnings);
        el.addEventListener("change", syncWarnings);
        syncWarnings();

        return {el, read: () => {
            const ops = [];
            const minVal = numeric(vrrMin, true, "Minimum VRR");
            const maxVal = numeric(vrrMax, true, "Maximum VRR");
            validateHfVrr(minVal, maxVal, vrrMin, vrrMax);
            const vrrChanged = minVal !== oldVrrMin || maxVal !== oldVrrMax;
            const clearingVrr = vrrChanged && oldVrrMin > 0 && minVal === 0 && maxVal === 0 && !rangeOnly.checked;
            if (clearingVrr && !vrrConfirm.checked) {
                invalid(vrrConfirm, "Confirm clearing active VRR feature flags, or check 'Keep VRR feature flags'.");
            }
            const tmdsVal = validateForumTmds(numeric(tmdsInp, true, "Max TMDS character rate"), tmdsInp, allowUnassigned.checked);
            const clearingDsc = oldDsc && !dscToggle.checked && !keepDsc.checked;
            if (clearingDsc && !dscConfirm.checked) {
                invalid(dscConfirm, "Confirm clearing DSC 1.2a fields, or check 'Keep DSC fields'.");
            }
            let chunkVal = undefined;
            if (chunkInp.value.trim() !== "") {
                chunkVal = numeric(chunkInp, true, "DSC max chunk");
                if (chunkVal < 0 || chunkVal > 64) invalid(chunkInp, "DSC max chunk must be 0 (reset existing byte) or 1–64 KiB.");
            }

            if (vrrChanged) {
                const vrrParams = {...rec, min_hz: minVal, max_hz: maxVal};
                if (rangeOnly.checked) vrrParams.range_only = true;
                if (cruPack.checked) vrrParams.cru_packing = true;
                ops.push({op: "set_vrr_range", params: vrrParams});
            }

            const feat = {...rec};
            let featChanged = false;
            const frlVal = Number(frlSel.value);
            if (frlVal !== oldFrl) { feat.max_frl_rate = frlVal; featChanged = true; }
            if (tmdsVal !== oldTmds) {
                feat.max_tmds_character_rate_mhz = tmdsVal;
                if (allowUnassigned.checked && tmdsVal > 600) feat.allow_unassigned = true;
                featChanged = true;
            }
            for (const [key, cb] of Object.entries(flagBoxes)) {
                if (clearingDsc && DSC_FLAG_KEYS.includes(key)) continue;
                if (cb.checked !== Boolean(d[key])) {
                    feat[key] = cb.checked;
                    featChanged = true;
                }
            }
            if (dscToggle.checked !== oldDsc) {
                feat.dsc_1p2 = dscToggle.checked;
                if (!dscToggle.checked) feat.keep_dsc_fields = keepDsc.checked;
                featChanged = true;
            }
            if (!clearingDsc) {
                const dscFrlVal = Number(dscFrlSel.value);
                if (dscFrlVal !== oldDscFrl) { feat.dsc_frl_rate = dscFrlVal; featChanged = true; }
                // Only emit dsc_max_slices when changed — avoids 0-byte no-op updates on short 7-11 byte records (C2.9).
                if (slicesSel.value !== oldSlices && slicesSel.value !== "") {
                    feat.dsc_max_slices = Number(slicesSel.value);
                    featChanged = true;
                }
                if (chunkInp.value.trim() !== oldChunk && chunkVal !== undefined) {
                    feat.dsc_max_chunk_kb = chunkVal;
                    featChanged = true;
                }
            }
            if (featChanged || (!ops.length && cruPack.checked)) {
                if (cruPack.checked) feat.cru_packing = true;
                ops.push({op: "set_hdmi_forum_features", params: feat});
            }
            return {ops};
        }};
    }

    function buildHdmiVsdbForm(ctx = {}) {
        const d = ctx.current || ctx.decoded || ctx.record?.decoded || {};
        const rec = ctx.fixed?.record_index != null ? {record_index: ctx.fixed.record_index} : {};
        const el = node("div", {class: "ew-fields"});
        el.append(hint("Edit HDMI physical address, legacy TMDS clock, deep color, content types, and latency fields. Only changed settings are emitted."));

        const oldAddr = d.source_physical_address ?? d.address ?? "0.0.0.0";
        const addrInp = node("input", {type: "text", autocomplete: "off", spellcheck: false, value: oldAddr, placeholder: "1.0.0.0"});
        addrInp.dataset.field = "address";
        attachTooltip(addrInp, "physical_address");
        const addrPreview = node("small", {class: "ew-hint", "aria-live": "polite"});
        const refreshAddr = () => {
            const parsed = parsePhysicalAddressParts(addrInp.value);
            if (parsed.empty) addrPreview.textContent = "Four dot-separated numbers 0–15 (hex A–F accepted, displayed as 10–15).";
            else if (parsed.error) addrPreview.textContent = parsed.error;
            else addrPreview.textContent = "Stored decimal: " + parsed.normalized + " · Hex: " + parsed.hex;
        };
        addrInp.addEventListener("input", refreshAddr);
        refreshAddr();
        const addrWrap = labelled("Physical address (A.B.C.D)", addrInp, "physical_address");
        addrWrap.append(addrPreview);

        const oldClock = Number(d.max_tmds_clock_mhz ?? d.clock_mhz ?? 0);
        const clockInp = node("input", {type: "text", inputMode: "numeric", autocomplete: "off", value: String(oldClock)});
        clockInp.dataset.field = "clock_mhz";
        clockInp.dataset.unit = "MHz";
        attachTooltip(clockInp, "clock_mhz");
        const clockWrap = labelled("Max TMDS clock (0–340 MHz, step 5)", clockInp, "clock_mhz");
        clockWrap.append(node("div", {class: "ew-inline"},
            button("340 MHz", () => { clockInp.value = "340"; }),
            button("Clear (0)", () => { clockInp.value = "0"; })));
        el.append(addrWrap, clockWrap);

        const dcKeys = ["dc_30bit", "dc_36bit", "dc_48bit", "dc_y444", "supports_ai", "dual_link_dvi"];
        const dcBoxes = {};
        const dcGroup = node("fieldset", {class: "ew-checks ew-wide", role: "group"}, node("legend", {}, "Deep color & link flags"));
        for (const key of dcKeys) {
            const cb = node("input", {type: "checkbox", checked: Boolean(d[key])});
            cb.dataset.field = key;
            attachTooltip(cb, key);
            dcBoxes[key] = cb;
            dcGroup.append(node("label", {}, cb, labelOf(key)));
        }
        el.append(dcGroup);

        const ctKeys = ["graphics", "photo", "cinema", "game"];
        const ctBoxes = {};
        const ctGroup = node("fieldset", {class: "ew-checks ew-wide", role: "group"}, node("legend", {}, "Content types"));
        for (const key of ctKeys) {
            const checked = Boolean(d["content_type_" + key] ?? d[key]);
            const cb = node("input", {type: "checkbox", checked});
            cb.dataset.field = key;
            attachTooltip(cb, key);
            ctBoxes[key] = cb;
            ctGroup.append(node("label", {}, cb, pretty(key)));
        }
        el.append(ctGroup);

        // Latency fields with explicit Absent / Unknown (0) / Unsupported (255) / Value (ms) modes (C2.11).
        const latDefs = [
            ["video", "Progressive video latency", d.latency_present, d.video_supported, d.video_latency_ms ?? d.video_ms, "video_ms"],
            ["audio", "Progressive audio latency", d.latency_present, d.audio_supported, d.audio_latency_ms ?? d.audio_ms, "audio_ms"],
            ["interlaced_video", "Interlaced video latency", d.interlaced_latency_present, d.interlaced_video_supported, d.interlaced_video_latency_ms ?? d.interlaced_video_ms, "interlaced_video_ms"],
            ["interlaced_audio", "Interlaced audio latency", d.interlaced_latency_present, d.interlaced_audio_supported, d.interlaced_audio_latency_ms ?? d.interlaced_audio_ms, "interlaced_audio_ms"],
        ];
        const latInitial = {};
        const latControls = {};
        const latGroup = node("fieldset", {class: "ew-list ew-wide", role: "group"},
            node("legend", {}, "Audio & video latency"),
            hint("Progressive video/audio must both be Absent or both present. Interlaced latency requires progressive latency. Value 0 ms means no delay and is distinct from Unknown (0) and Unsupported (255)."));
        for (const [key, lbl, present, supported, msVal, tipKey] of latDefs) {
            const mode = !present ? "absent" : supported === false ? "unsupported" : (supported === true && msVal != null) ? "value" : "unknown";
            latInitial[key] = {mode, ms: msVal ?? null};
            const sel = choices([["absent", "Absent"], ["unknown", "Unknown (0)"], ["unsupported", "Unsupported (255)"], ["value", "Value (ms)"]], mode);
            sel.dataset.field = key + "_latency_mode";
            attachTooltip(sel, tipKey);
            const inp = node("input", {type: "text", inputMode: "numeric", autocomplete: "off",
                value: msVal != null ? String(msVal) : "", placeholder: "0–500 ms (even)"});
            inp.dataset.field = key + "_ms";
            inp.dataset.unit = "ms";
            attachTooltip(inp, tipKey);
            const inpWrap = labelled(lbl + " (ms)", inp, tipKey);
            const sync = () => { inpWrap.hidden = sel.value !== "value"; };
            sel.addEventListener("change", sync);
            sync();
            latControls[key] = {sel, inp, lbl};
            latGroup.append(node("div", {class: "ew-data-row"}, labelled(lbl, sel, tipKey), inpWrap));
        }
        el.append(latGroup);

        const allowUnassigned = node("input", {type: "checkbox"});
        allowUnassigned.dataset.field = "allow_unassigned";
        const cruPack = node("input", {type: "checkbox"});
        cruPack.dataset.field = "cru_packing";
        el.append(cruDetails("Compatibility / offline draft options",
            node("label", {class: "ew-toggle"}, allowUnassigned, labels.allow_unassigned),
            node("label", {class: "ew-toggle"}, cruPack, "Compact trailing empty HDMI fields")));

        return {el, read: () => {
            const ops = [];
            const nextAddr = parsePhysicalAddress(addrInp, true);
            const parsedOld = parsePhysicalAddressParts(oldAddr);
            if (nextAddr !== (parsedOld.normalized ?? oldAddr)) {
                ops.push({op: "set_hdmi_physical_address", params: {...rec, address: nextAddr}});
            }
            const parsedClock = numeric(clockInp, true, "Max TMDS clock");
            if (parsedClock !== oldClock) {
                const nextClock = validateLegacyTmds(parsedClock, clockInp, allowUnassigned.checked);
                const p = {...rec, clock_mhz: nextClock};
                if (allowUnassigned.checked && nextClock > 340) p.allow_unassigned = true;
                ops.push({op: "set_hdmi_tmds_clock", params: p});
            }
            const dcParams = {...rec};
            let dcChanged = false;
            for (const key of dcKeys) {
                if (dcBoxes[key].checked !== Boolean(d[key])) {
                    dcParams[key] = dcBoxes[key].checked;
                    dcChanged = true;
                }
            }
            if (dcChanged) ops.push({op: "set_hdmi_deep_color", params: dcParams});

            const ctParams = {...rec};
            let ctChanged = false;
            for (const key of ctKeys) {
                const was = Boolean(d["content_type_" + key] ?? d[key]);
                if (ctBoxes[key].checked !== was) {
                    ctParams[key] = ctBoxes[key].checked;
                    ctChanged = true;
                }
            }
            if (ctChanged) ops.push({op: "set_hdmi_content_types", params: ctParams});

            // Validate latency pairs and compute minimal delta.
            const states = {};
            for (const [key, {sel, inp, lbl}] of Object.entries(latControls)) {
                const mode = sel.value;
                let ms = null;
                if (mode === "value") {
                    ms = numeric(inp, true, lbl);
                    if (ms < 0 || ms > 500 || ms % 2 !== 0) {
                        invalid(inp, lbl + " must be an even value from 0 to 500 ms (step 2 ms).");
                    }
                }
                states[key] = {mode, ms};
            }
            const progPresent = states.video.mode !== "absent";
            const audioPresent = states.audio.mode !== "absent";
            if (progPresent !== audioPresent) {
                invalid(latControls.audio.sel, "Progressive video and audio latency must both be Absent or both present.");
            }
            const intVidPresent = states.interlaced_video.mode !== "absent";
            const intAudPresent = states.interlaced_audio.mode !== "absent";
            if (intVidPresent !== intAudPresent) {
                invalid(latControls.interlaced_audio.sel, "Interlaced video and audio latency must both be Absent or both present.");
            }
            if (intVidPresent && !progPresent) {
                invalid(latControls.video.sel, "Interlaced latency requires progressive video and audio latency to be present.");
            }
            const latChanged = Object.keys(states).some(k =>
                states[k].mode !== latInitial[k].mode ||
                (states[k].mode === "value" && states[k].ms !== latInitial[k].ms));
            if (latChanged) {
                const lp = {...rec};
                if (!progPresent) {
                    lp.include = false;
                } else {
                    lp.include = true;
                    lp.include_interlaced = intVidPresent;
                    const unknown = [];
                    const activeKeys = intVidPresent ? ["video", "audio", "interlaced_video", "interlaced_audio"] : ["video", "audio"];
                    for (const k of activeKeys) {
                        const s = states[k];
                        const init = latInitial[k];
                        if (s.mode === init.mode && (s.mode !== "value" || s.ms === init.ms)) continue;
                        if (s.mode === "unknown") unknown.push(k);
                        else if (s.mode === "unsupported") lp[k + "_supported"] = false;
                        else if (s.mode === "value") lp[k + "_ms"] = s.ms;
                    }
                    if (unknown.length) lp.unknown = unknown;
                }
                ops.push({op: "set_hdmi_latency", params: lp});
            }
            if (cruPack.checked) {
                if (ops.length) ops[ops.length - 1].params.cru_packing = true;
                else ops.push({op: "set_hdmi_deep_color", params: {...rec, cru_packing: true}});
            }
            return {ops};
        }};
    }

    shell.buildHdmiForumForm = buildHdmiForumForm;
    shell.buildHdmiVsdbForm = buildHdmiVsdbForm;

    shell.editorFields = Object.freeze({node,button,choices,option,hint,labelled,title,pretty,labelOf,pictureAspects,
        audioRateMask: extension => cruExtensionRates[extension] ?? 127,
        otherVideoModes, videoParams, standardSize,
        timingUnits, timingLineUnits, timingTransition, timingProbe, timingReadout, calculateTiming, encodedTiming,
        supportsMargins,
        listDestination, ctaListSpace,
        productCodeField, cruDetails, friendlyValidationMessage, filterVideoModes,
        buildHdmiForumForm, buildHdmiVsdbForm,
        form:ctx=>ctx.plan ? planForm() : ctx.operation === "program_timing" ? timingForm(ctx) :
            ctx.operation === "set_displayid_tiled_topology" ? tileForm(ctx) : genericForm(ctx)});
})();
