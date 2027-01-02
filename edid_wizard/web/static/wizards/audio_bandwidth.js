/* Guided probing task: strip extra audio for bandwidth or add LPCM / passthrough formats. */
(() => {
    "use strict";

    const SPEAKER_LABELS = [
        ["fl_fr", "FL/FR"],
        ["lfe", "LFE"],
        ["fc", "FC"],
        ["bl_br", "BL/BR"],
        ["bc", "BC"],
        ["flc_frc", "FLC/FRC"],
        ["rlc_rrc", "RLC/RRC"],
        ["flw_frw", "FLW/FRW"],
        ["tpfl_tpfr", "TpFL/TpFR"],
        ["tpc", "TpC"],
        ["tpfc", "TpFC"],
        ["ls_rs", "LS/RS"],
        ["lfe2", "LFE2"],
        ["tpbc", "TpBC"],
        ["sil_sir", "SiL/SiR"],
        ["tpsil_tpsir", "TpSiL/TpSiR"],
        ["tpbl_tpbr", "TpBL/TpBR"],
        ["btfc", "BtFC"],
        ["btfl_btfr", "BtFL/BtFR"],
        ["tpls_tprs", "TpLS/TpRS"],
    ];

    const UNLOCK_PRESETS = [
        {
            id: "lpcm-5.1",
            label: "LPCM 5.1 (48 kHz, 24-bit)",
            speakerLayout: "linux-5.1",
            params: {
                format_code: 1,
                channels: 6,
                sample_rates_khz: [48],
                bit_depths: [16, 20, 24],
            },
        },
        {
            id: "lpcm-7.1",
            label: "LPCM 7.1 (48 kHz, 24-bit)",
            speakerLayout: "linux-7.1",
            params: {
                format_code: 1,
                channels: 8,
                sample_rates_khz: [48],
                bit_depths: [16, 20, 24],
            },
        },
        {
            id: "truehd-mat",
            label: "Dolby TrueHD / Atmos (MAT)",
            params: {
                format_code: 12,
                channels: 8,
                sample_rates_khz: [48, 96, 192],
                format_flags: 1,
            },
        },
        {
            id: "dts-hd-ma",
            label: "DTS-HD MA",
            params: {
                format_code: 11,
                channels: 8,
                sample_rates_khz: [48, 96, 192],
                format_flags: 0,
            },
        },
        {
            id: "ac3-5.1",
            label: "AC-3 / Dolby Digital 5.1",
            params: {
                format_code: 2,
                channels: 6,
                sample_rates_khz: [32, 44.1, 48],
                max_bitrate_kbps: 640,
            },
        },
    ];

    function formatSad(sad) {
        const parts = [sad.codec_name || `Format ${sad.format_code}`];
        if (sad.max_channels != null) parts.push(`${sad.max_channels} ch`);
        if (Array.isArray(sad.sample_rates_khz) && sad.sample_rates_khz.length) {
            parts.push(`${sad.sample_rates_khz.join("/")} kHz`);
        }
        if (Array.isArray(sad.bit_depths) && sad.bit_depths.length) {
            parts.push(`${sad.bit_depths.join("/")}-bit`);
        }
        if (sad.max_bitrate_kbps != null && sad.max_bitrate_kbps > 0) {
            parts.push(`max ${sad.max_bitrate_kbps} kbps`);
        }
        return parts.join(" · ");
    }

    function extendedTagCode(row) {
        if (row?.tag !== 7 || typeof row.payload !== "string" || row.payload.length < 2) return null;
        const code = parseInt(row.payload.slice(0, 2), 16);
        return Number.isFinite(code) ? code : null;
    }

    function formatVendorAudio(row) {
        const payload = typeof row?.payload === "string" ? row.payload.toLowerCase() : "";
        if (payload.startsWith("1146d000")) {
            const d = row.decoded;
            if (d && typeof d === "object") {
                const zones = [];
                if (d.center_zone) zones.push("center");
                if (d.surround_zone) zones.push("surround");
                if (d.height_zone) zones.push("height");
                if (d.headphone_only) zones.push("headphone-only");
                if (d.mat_pcm_48_only) zones.push("48 kHz MAT PCM");
                const parts = [`Dolby Audio VSADB (0x11, v${d.version ?? 0})`];
                if (zones.length) parts.push(zones.join(", "));
                return parts.join(" · ");
            }
            return "Dolby Audio VSADB (0x11)";
        }
        if (payload.length >= 8) {
            const oui = `${payload.slice(6, 8)}-${payload.slice(4, 6)}-${payload.slice(2, 4)}`.toUpperCase();
            return `Vendor-Specific Audio Data Block (0x11, OUI ${oui})`;
        }
        return "Vendor-Specific Audio Data Block (0x11)";
    }

    function formatHdmiAudio(row) {
        const d = row?.decoded;
        if (!d || typeof d !== "object") return "HDMI Audio Data Block (0x12)";
        const parts = ["HDMI Audio (0x12)"];
        if (d.max_streams != null) parts.push(`${d.max_streams} stream(s)`);
        if (d.non_mixed) parts.push("non-mixed");
        if (Array.isArray(d.descriptors) && d.descriptors.length) {
            parts.push(`${d.descriptors.length} 3D descriptor(s)`);
        }
        return parts.join(" · ");
    }

    function formatRoomConfig(row) {
        const d = row?.decoded;
        if (!d || typeof d !== "object") return "Room Configuration Data Block (0x13)";
        const parts = ["Room Configuration (0x13)"];
        if (d.speaker_count != null) parts.push(`${d.speaker_count} speaker(s)`);
        if (d.has_locations) parts.push("with locations");
        return parts.join(" · ");
    }

    function formatSpeakerLocations(row) {
        const d = row?.decoded;
        if (Array.isArray(d) && d.length) {
            return `Speaker Locations (0x14) · ${d.length} descriptor(s)`;
        }
        return "Speaker Locations Data Block (0x14)";
    }

    function isStereoLpcm(sad) {
        return Boolean(
            sad
            && sad.format_code === 1
            && sad.max_channels != null
            && sad.max_channels >= 2
            && Array.isArray(sad.sample_rates_khz) && sad.sample_rates_khz.length > 0
            && Array.isArray(sad.bit_depths) && sad.bit_depths.length > 0,
        );
    }

    function isMinimalStereoSad(sad) {
        return Boolean(
            sad
            && sad.format_code === 1
            && sad.max_channels === 2
            && Array.isArray(sad.sample_rates_khz) && sad.sample_rates_khz.length === 1
            && Number(sad.sample_rates_khz[0]) === 48
            && Array.isArray(sad.bit_depths) && sad.bit_depths.length === 1
            && Number(sad.bit_depths[0]) === 16,
        );
    }

    function scanAudio(doc, ctaGroups) {
        const sads = [];
        const rawSads = [];
        const extraBlocks = [];
        const speakers = new Set();
        const basicAudioBlocks = [];
        let hasPhysicalCta = false;
        let hasSpeakerBlock = false;
        let hasSpeakerPositions = false;
        let audioBlockCount = 0;

        for (const ext of doc?.extensions || []) {
            if (ext.tag !== 2 || ext.error || !ext.decoded) continue;
            if ((ext.decoded.revision ?? 0) >= 2) {
                hasPhysicalCta = true;
                if (ext.decoded.basic_audio || ext.header?.basic_audio) {
                    basicAudioBlocks.push(`CTA block ${ext.index}`);
                }
            }
        }

        for (const group of ctaGroups(doc)) {
            for (const row of group.rows || []) {
                if (row.tag === 1) {
                    audioBlockCount++;
                    if (Array.isArray(row.decoded) && row.decoded.length) {
                        for (const sad of row.decoded) {
                            rawSads.push(sad);
                            sads.push(`${group.label}: ${formatSad(sad)}`);
                        }
                    } else {
                        extraBlocks.push(`${group.label}: Audio Data Block`);
                    }
                } else if (row.tag === 4) {
                    hasSpeakerBlock = true;
                    if (row.decoded) {
                        for (const [key, label] of SPEAKER_LABELS) {
                            if (row.decoded[key]) {
                                speakers.add(label);
                                hasSpeakerPositions = true;
                            }
                        }
                    }
                } else {
                    const extCode = extendedTagCode(row);
                    if (extCode === 0x11) {
                        extraBlocks.push(`${group.label}: ${formatVendorAudio(row)}`);
                    } else if (extCode === 0x12) {
                        extraBlocks.push(`${group.label}: ${formatHdmiAudio(row)}`);
                    } else if (extCode === 0x13) {
                        extraBlocks.push(`${group.label}: ${formatRoomConfig(row)}`);
                    } else if (extCode === 0x14) {
                        extraBlocks.push(`${group.label}: ${formatSpeakerLocations(row)}`);
                    }
                }
            }
        }

        const hasAudioRecords = audioBlockCount > 0 || hasSpeakerBlock || extraBlocks.length > 0;
        const hasAnyAudio = hasAudioRecords || basicAudioBlocks.length > 0;
        const canKeepBasicStereo = basicAudioBlocks.length > 0
            || (!hasPhysicalCta && rawSads.some(isStereoLpcm));
        const alreadyMinimalStereo = audioBlockCount === 1
            && !hasSpeakerBlock
            && extraBlocks.length === 0
            && rawSads.length === 1
            && isMinimalStereoSad(rawSads[0])
            && (!hasPhysicalCta || basicAudioBlocks.length > 0);

        return {
            sads,
            rawSads,
            extraBlocks,
            speakers: Array.from(speakers),
            basicAudioBlocks,
            hasPhysicalCta,
            hasSpeakerBlock,
            hasSpeakerPositions,
            hasAudioRecords,
            hasAnyAudio,
            canKeepBasicStereo,
            alreadyMinimalStereo,
        };
    }

    function renderAudioSummary(add, list, parent, info, emptyText) {
        const items = [...info.sads, ...info.extraBlocks];
        list(parent, items.length ? items : [emptyText]);
        add(parent, "p",
            info.speakers.length
                ? `Speaker allocation: ${info.speakers.join(", ")}`
                : info.hasSpeakerBlock
                    ? "Speaker allocation: present (no speakers flagged)"
                    : "Speaker allocation: none",
            "wiz-help");
        add(parent, "p",
            info.basicAudioBlocks.length
                ? `CTA Basic Audio flag: enabled (${info.basicAudioBlocks.join(", ")})`
                : "CTA Basic Audio flag: off",
            "wiz-help");
    }

    window.registerWizard({
        id: "audio-bandwidth",
        title: "Audio & passthrough",
        reviewTitle: "audio capabilities",
        description: "Strip extra audio to reclaim HDMI blanking bandwidth, or add LPCM 5.1/7.1 and bitstream passthrough.",
        checkEligibility(doc, ui) {
            return ui.ctaGroups(doc).length ? "" : "Requires an editable CTA-861 extension.";
        },
        build({root, doc, ui, prefill}) {
            const {add, group, button, select, check, list, visible, ctaGroups, withCtaTarget} = ui;
            const pf = prefill && typeof prefill === "object" ? prefill : {};
            const groups = ctaGroups(doc);
            if (!groups.length) {
                add(root, "p", "This document has no editable CTA-861 extension. Add one in Expert → Extensions first.", "wiz-warning");
                if (ui.jumpToExpert) {
                    const row = add(root, "div", null, "wiz-chips");
                    button(row, "Open Expert → Extensions", () => ui.jumpToExpert("extensions"));
                }
                return null;
            }

            const info = scanAudio(doc, ctaGroups);
            const currentBox = group(root, "Current CTA audio");
            renderAudioSummary(
                add,
                list,
                currentBox,
                info,
                "No audio format descriptors (SADs) or extended audio blocks listed.",
            );

            const actionBox = group(root, "Audio task");
            const defaultMode = info.hasAnyAudio ? "strip" : "unlock";
            const initMode = pf.mode === "unlock" || pf.mode === "strip"
                ? pf.mode
                : (pf.keep_basic_stereo !== undefined ? "strip" : defaultMode);
            const mode = select(actionBox, "audio-mode", "Action", [
                ["strip", "Strip extra audio to save link bandwidth"],
                ["unlock", "Add / restore audio or passthrough format"],
            ], {value: initMode});

            // Strip mode controls
            const stripBox = group(
                root,
                "Bandwidth reduction",
                "Removes extra Audio Data Blocks, Speaker Allocation, HDMI Audio, Room Configuration, Speaker Locations, and Vendor-Specific Audio Data Blocks.",
            );
            const initKeepStereo = pf.keep_basic_stereo !== undefined
                ? Boolean(pf.keep_basic_stereo)
                : (!info.hasAudioRecords || info.canKeepBasicStereo);
            const keepStereo = check(
                stripBox,
                "audio-keep-stereo",
                "Keep basic stereo LPCM (2 ch, 48 kHz, 16-bit)",
                initKeepStereo,
                {note: "Uncheck to strip all CTA audio blocks and clear the basic audio flag."},
            );

            // Unlock mode controls
            const unlockBox = group(
                root,
                "Add / restore audio or passthrough format",
                "Select a format preset to add to the CTA Audio Data Block (creates one if none exists).",
            );
            const targetSelect = groups.length > 1
                ? select(
                    unlockBox,
                    "audio-target",
                    "Target CTA block",
                    groups.map((g, i) => [i, g.label]),
                    {value: 0},
                )
                : null;
            const chips = add(unlockBox, "div", null, "wiz-chips");
            let selectedPresetId = UNLOCK_PRESETS[0].id;
            const chipButtons = new Map();
            const presetNote = add(unlockBox, "p", "", "wiz-help");

            function updateUnlockUi() {
                const active = UNLOCK_PRESETS.find(p => p.id === selectedPresetId) || UNLOCK_PRESETS[0];
                for (const [id, btn] of chipButtons.entries()) {
                    btn.setAttribute("aria-pressed", String(id === active.id));
                }
                if (active.speakerLayout && !info.hasSpeakerPositions) {
                    presetNote.textContent =
                        `Selected: ${active.label}. Also adds Speaker Allocation layout '${active.speakerLayout}' (CTA-861-J / Linux ASoC compatible).`;
                } else if (active.speakerLayout) {
                    presetNote.textContent =
                        `Selected: ${active.label}. Existing Speaker Allocation is preserved (adjust positions in Expert → Extensions if needed).`;
                } else {
                    presetNote.textContent = `Selected: ${active.label}.`;
                }
            }

            for (const preset of UNLOCK_PRESETS) {
                const btn = button(chips, preset.label, () => {
                    selectedPresetId = preset.id;
                    updateUnlockUi();
                    mode.dispatchEvent(new Event("change", {bubbles: true}));
                    ui.requestLivePreview?.();
                });
                chipButtons.set(preset.id, btn);
            }
            updateUnlockUi();

            function syncModeVisibility() {
                const isStrip = mode.value === "strip";
                stripBox.hidden = !isStrip;
                keepStereo.disabled = !isStrip;
                unlockBox.hidden = isStrip;
                if (targetSelect) visible(targetSelect, !isStrip);
                for (const btn of chipButtons.values()) btn.disabled = isStrip;
            }
            mode.addEventListener("change", syncModeVisibility);
            syncModeVisibility();

            // Auto-preview only when the initial Strip action produces a real change without error.
            const stripWillChange = mode.value === "strip" && (
                keepStereo.checked
                    ? (info.hasAudioRecords && info.canKeepBasicStereo && !info.alreadyMinimalStereo)
                    : info.hasAnyAudio
            );
            if (stripWillChange) {
                ui.requestLivePreview?.();
            }

            return {
                collect() {
                    if (mode.value === "strip") {
                        return [{
                            type: "strip_audio_for_bandwidth",
                            params: {keep_basic_stereo: keepStereo.checked},
                        }];
                    }
                    const preset = UNLOCK_PRESETS.find(p => p.id === selectedPresetId) || UNLOCK_PRESETS[0];
                    const targetIndex = targetSelect ? Number(targetSelect.value) : 0;
                    const target = groups[targetIndex] || groups[0];
                    const hasAudioBlock = (target.rows || []).some(r => r.tag === 1);
                    const params = {
                        format_code: preset.params.format_code,
                        channels: preset.params.channels,
                        sample_rates_khz: preset.params.sample_rates_khz.slice(),
                    };
                    if (preset.params.bit_depths) params.bit_depths = preset.params.bit_depths.slice();
                    if (preset.params.max_bitrate_kbps !== undefined) {
                        params.max_bitrate_kbps = preset.params.max_bitrate_kbps;
                    }
                    if (preset.params.format_flags !== undefined) {
                        params.format_flags = preset.params.format_flags;
                    }
                    if (!hasAudioBlock) params.create = true;
                    if (preset.speakerLayout && !info.hasSpeakerPositions) {
                        params.speaker_layout = preset.speakerLayout;
                    }
                    return [withCtaTarget({type: "add_audio_format", params}, target)];
                },
                summarize(parent, result, steps) {
                    const step = steps[0];
                    const after = scanAudio(result, ctaGroups);
                    if (step.type === "strip_audio_for_bandwidth") {
                        add(parent, "strong",
                            step.params.keep_basic_stereo
                                ? "Stripped extra audio (kept basic stereo LPCM)"
                                : "Stripped all CTA audio blocks");
                    } else {
                        const preset = UNLOCK_PRESETS.find(p => p.id === selectedPresetId);
                        add(parent, "strong", `Added ${preset ? preset.label : "audio format"}`);
                        if (step.params.speaker_layout) {
                            add(parent, "p", `Speaker allocation set to ${step.params.speaker_layout}.`, "wiz-help");
                        }
                    }
                    renderAudioSummary(
                        add,
                        list,
                        parent,
                        after,
                        "No audio format descriptors or extended audio blocks remain.",
                    );
                },
            };
        },
    });
})();
