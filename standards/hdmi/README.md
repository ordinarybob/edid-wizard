# HDMI capability evidence

This directory checks the HDMI and HDMI Forum records carried in CTA collections. It covers the legacy vendor block, both forms of the Forum capability block and the extension count override. The review date is 2026-12-16.

The [HDMI Forum](https://hdmiforum.org/about/faq/) identifies **HDMI 2.2**, released [June 25, 2025](https://hdmiforum.org/hdmi-forum-releases-version-2-2-of-the-hdmi-specification/), as the current edition. It supersedes 2.1b and still depends on [HDMI 1.4b](https://www.hdmi.org/spec/hdmi1_4b). The publisher distributes full specifications to Adopters. Its [3D request form](https://www.hdmi.org/requestform/clickrequestasync?docId=22) also requires contact details and acceptance of terms. No login, form submission, purchase or acceptance was used.

## Reading the evidence

[Sources](sources.csv) identifies editions, public access paths and independent decoders. [Rules](rules.csv) maps the evidence to code and checks in [check.py](check.py) or the application test suite. A normative row records an edition-specific requirement found in visible standards text. An implementation row records decoder behavior. Partial rows identify narrower evidence or tests. Unavailable rows mark publication or access information without a full clause comparison.

The accessible clause evidence comes from public third-party mirrors of [1.4b](https://studylib.net/doc/26994387/hdmi1.4b), [2.0](https://picture.iczhiku.com/resource/eetop/syiWUkhWrFTYQvcv.pdf#page=108), [2.1](https://it.scribd.com/document/797508292/HDMI2-1), [2.1b Amendment A2](https://www.scribd.com/document/822301883/Amendment-No-A2-to-HDMI-Specification-Version-2-1b-for-Forum-Members) and [CTA-861-I](https://www.scribd.com/document/800341552/ANSI-CTA-861-I-Errata-Updated). Their authenticity and redistribution rights are unverified. No publication or external code is bundled. The amendment only establishes the provisions visible there. The 2017 edition and the release notices for 2.0a, 2.0b, 2.1a and 2.1b do not establish the exact requirements in 2.2.

## Reproduce the checks

Run from the source root. To test another checkout, replace the final dot with the directory containing the application package.

```sh
python3 -I -B standards/hdmi/check.py .
```

The script uses only the Python standard library and the selected application. It builds independent synthetic EDIDs, computes their checksums, compares serialized bytes and exercises export and activation validation in memory. No hardware query, EDID write, display change or network access is needed. A mismatch exits nonzero.

| Reference | How to reproduce it |
| --- | --- |
| [HDMI VICs](vic.csv) | Use 1.4b Table 8-14 for nominal geometry and 2.1 Table 10-2 for equivalent CTA numbers. Multiply both totals by the nominal frequency for the clock in Hz. HDMI VIC 4 uses 24 Hz in 1.4b. CTA VIC 98 also admits a fractional counterpart. |
| [Forum flags](bits.csv) | Count from payload index zero, excluding the CTA tag-length byte. An HF-VSDB begins with `D8 5D C4`. An HF-SCDB begins with `79 00 00`. Set each bit alone, using bit 0 for the least significant bit. Field storage can be tested independently of complete sink validity. |
| [FRL rates](frl.csv) | Multiply lanes by Gbit/s per lane. The 2017 text supports codes 0–6. The [publisher overview](https://www.hdmi.org/spec/hdmi2) confirms aggregate rates for the three higher levels. [Linux DRM](https://raw.githubusercontent.com/torvalds/linux/141b164bbe186423e295b139e40e8e2d11cf1341/drivers/gpu/drm/drm_edid.c) supplies their exact selector and lane mappings for both main and DSC FRL. |
| [VRR](vrr.csv) | Pack the six-bit minimum beneath the top two bits of the maximum. The next byte is the low eight bits. Zero maximum with a supported minimum means the timing supplies the ceiling. The probes distinguish a missing low byte from an explicit zero low byte. |
| [DSC slices](slices.csv) | Use the count and clock numerator from 2.1 §10.3.2. Divide the numerator by the pixel encoding adjustment for a per-slice clock. Code 7 selects 16 slices at 400 MHz before adjustment. [libdisplay-info 0.4.0](https://deb.debian.org/debian/pool/main/libd/libdisplay-info/libdisplay-info_0.4.0.orig.tar.bz2) and the pinned Linux DRM EDID decoder agree. [edid-decode 1.32.0](https://deb.debian.org/debian/pool/main/v/v4l-utils/v4l-utils_1.32.0.orig.tar.xz) labels it 12 at 600 MHz. |
| [Transport cases](link.csv) | Compare the character rate with the applicable legacy or high-rate TMDS band. At 8 bpc, 4:2:0-only transport halves the character requirement. Independently test SCDC and FRL prerequisites. The FRL estimate uses 16 payload bits per 18 coded bits as an upper bound. |

HDMI 2.1 §7.1 (p. 179) limits 4:2:0 to progressive video with a base pixel clock of at least 590 MHz and no pixel repetition. This limit applies before Fast Vactive. A length-one capability map covers eligible regular CTA video entries within the link budget. DisplayID and Video Format Data Blocks carry their own sampling flags, subject to interface limits under [CTA-861.7 §7.5.17.4](https://studylib.net/doc/28165048/cta-861.7-final). The editor can preserve an inherited exception without using it to justify a new HDMI limit.

[Unigraf, Figure 2 on page 7](https://www.unigraf.fi/app/uploads/2026/04/Whitepaper-FRL-Link-Training-and-Beyond.pdf#page=7) lists FRL7, FRL8 and FRL9 with four lanes at 16, 20 and 24 Gbit/s per lane. That yields raw totals of 64, 80 and 96 Gbit/s. The surrounding text mentions six rates despite the nine FRL rows in the figure. The table corroborates link rates only. It supplies no DSC field mapping.

## Can the display reach the advertised VRR maximum?

The [public mirror of HDMI 2.1 (2017)](https://it.scribd.com/document/797508292/HDMI2-1), §7.6 p. 190 and §7.6.3 pp. 203–204, ties the maximum to progressive timings of at least 50 Hz. A mode inferred by a driver cannot establish display support. With `CNMVRR=0`, at least one advertised timing must reach an explicit maximum. For example, if a 130 Hz cap leaves 120 Hz as the fastest eligible timing, 120 Hz is the highest explicit ceiling the remaining modes support. A zero maximum follows the selected timing.

With `CNMVRR=1`, VRR can shorten the extended vertical front porch created by Fast Vactive (FVA). This requires FVA support and a nonzero VRR minimum (§10.3.2, p. 348). For each eligible timing, divide the available link bandwidth by the base pixel clock times 24 bits per pixel, round down and limit the factor to 1–16 (§7.6.1, Table 7-13). TMDS supplies 24 bits per character period. For FRL, multiply the aggregate lane rate by `16/18 × (1 − 0.02184)`. Table 7-13 specifies the four-lane overhead from Table 6-41 even for a three-lane link.

For 720p60 with a 74.25 MHz clock, 1,650 pixels per line, 750 lines and 720 active lines, a factor of three gives `74,250,000 × 3 / (1,650 × (720 + 3 × 30)) ≈ 166.67 Hz`. That timing supports an explicit maximum of 166 Hz. Table 7-17 uses a 375 MHz TMDS limit allowing a factor of five, giving 258.62 Hz. The highest result across all advertised timings in that example allows a ceiling of 258 Hz. A lower valid ceiling is also permitted.

**Application policy.** The [validator](../../edid_wizard/validation.py) checks that a listed timing has a known pixel clock and fits an advertised transport. For example, a 297 MHz 1080p120 timing on a 165 MHz TMDS link cannot justify a new 120 Hz maximum unless another usable path exists. The checks include declared 4:2:0 support and the slice, line and link limits of an existing DSC configuration. The FVA calculation credits up to 48 Gbit/s of FRL capacity, the highest rate covered by the 2017 table.

An unrelated edit can preserve an inherited discrepancy while the maximum stays unchanged and the achievable rate does not fall. A [refresh cap](../../edid_wizard/modifier/_adaptive.py) can retain a nominal maximum such as 144 Hz for a 143.988 Hz timing when its support remains intact. An exact VRR request checks the maximum without rounding up, even if the record already contains that value.

An explicit HDMI maximum starts at 100 Hz. To request 60 Hz, the editor must use zero, which follows the active timing. If Linux can still select a faster progressive timing, first cap the refresh rate or choose a higher maximum. The [goal checks](../../edid_wizard/modifier/goals.py) include Linux timing aliases and inferred modes when checking this upper bound. Those additional modes cannot establish display support for a higher maximum.

The standalone HDMI checker covers the encoded VRR fields. The application tests exercise the calculation and editing policy separately.

| Application tests | Cases |
| --- | --- |
| [Retaining a supporting timing](../../tests/test_delivery.py) | `test_hdmi_vrr_requires_a_retained_base_timing` and `test_hdmi_vrr_preserves_an_inherited_fractional_discrepancy_until_support_is_removed` |
| [FVA calculation and dependencies](../../tests/test_delivery.py) | `test_hdmi_fva_vrr_ceiling`, `test_hdmi_fva_vrr_rechecks_the_edited_link` and `test_hdmi_fva_dependencies_and_vrr_disable` |
| [Choosing a cap](../../tests/test_goal_integrity.py) | `test_hdmi_cap_uses_achievable_vrr_maximum`, `test_hdmi_cap_preserves_a_lower_fixed_limit` and `test_hdmi_cap_does_not_round_up_a_fractional_timing` |
| [Exact requests and FVA](../../tests/test_goal_integrity.py) | `test_exact_hdmi_vrr_goal_requires_achievable_maximum` and `test_hdmi_cap_can_use_negative_mvrr_with_fast_vactive` |
| [VRR transport](../../tests/test_signal_limits_checks.py) | `test_inherited_link_excess_cannot_back_a_new_hdmi_vrr_limit` and `test_hdmi_vrr_accepts_a_supported_alternate_transport` |
| [Mode-dependent maximum](../../tests/test_range_limits.py) | `test_inferred_modes_count_toward_link_and_mode_dependent_vrr_budgets` |

## Other fields and limits

**DSC chunk capacity.** An active DSC declaration with a present six-bit code represents `1024 × (code + 1)` bytes per line. The harness checks all 64 codes in both Forum forms. A missing field has no declared capacity. The editor accepts 1–64 KiB. Input 0 resets the encoded bits without adding a missing byte. Resetting a present field with DSC enabled therefore leaves 1 KiB. The raw code is always kept separate. [NVIDIA 620.85.02](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/src/common/modeset/timing/nvt_edidext_861.c#L3932-L3934) records zero for code 0 and adds one for positive codes. Its [packet code](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/src/common/modeset/hdmipacket/nvhdmipkt_C671.c#L480) multiplies that value by 1024. The review flags a present zero when DSC is enabled.

**When a timing relies on DSC.** The [transport checks](check.py) use the 2017 edition cited in [the source list](sources.csv). For a progressive timing with DSC_All_bpp clear, the validator matches the clock, totals and sync against the primary formats in §7.8.3. It considers the 4:2:2 alternative when both CTA color bits are present. For example, a 4096 × 2160 timing at 120 Hz (VIC 219) needs 6144 bytes per line at either primary setting. Extra color depths do not authorize arbitrary compression. With DSC_All_bpp set, 8 compressed bits per pixel fit that RGB line into 4096 bytes.

For a timing outside those primary formats, the validator cannot use a guessed RGB or 4:2:2 target to support a change. Native 4:2:0 has its own capability and a separate lower bound. The 2017 recommendations for 4:2:0 in Table 7-36 are separate from the required primary formats. The checks preserve inherited discrepancies on unrelated edits. They do not model every packet overhead, audio load, source encoder or negotiated link.

**DSC selector 7.** The [AMD display patch](https://mail-archive.com/amd-gfx%40lists.freedesktop.org/msg143384.html) converts the DRM pair of 16 slices at 400 MHz to code 7. Its receiver path exposes at most 12 slices at 600 Mpixel/s per slice in mode 0. NVIDIA [610.57.04](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/610.57.04/src/common/modeset/timing/nvt_edidext_861.c#L3911-L3921) decodes 16 at 400 MHz. [615.71.09](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/615.71.09/src/common/modeset/timing/nvt_edidext_861.c#L3911-L3922) decodes 12 at 600 MHz and recognizes code 8 as 12 at 900 MHz. These releases do not establish the HDMI 2.1b or 2.2 field definition.

The editor keeps the 2017 field interpretation, offers selectors 0–7 and warns about active DSC with code 7. During a trial, verify the active refresh rate and color format before confirming. New full-rate timings still need to fit the uncompressed link budget.

The [615.71.09 HDMI packet code](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/615.71.09/src/common/modeset/hdmipacket/nvhdmipkt_C671.c#L517-L552) uses 400 Mpixel/s for mode 0 only when the parsed number equals 400. A parsed 600 selects 340 for RGB and 4:4:4, and 680 for native 4:2:2 and 4:2:0. [PPS generation](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/615.71.09/src/common/modeset/timing/nvt_dsc_pps.c#L1853-L1865) checks the resulting throughput even when the slice width is given. The [mode constants](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/615.71.09/src/common/modeset/timing/nvt_dsc_pps.h#L132-L171) share the same 680 value.

[NVIDIA 620.85.02](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/src/common/modeset/timing/nvt_edidext_861.c#L3911-L3924) reads the same selectors as 615.71.09. Its [HDMI packet code](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/src/common/modeset/hdmipacket/nvhdmipkt_C671.c#L517-L572) now selects 600 and 900 Mpixel/s for RGB or 4:4:4. [PPS generation](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/src/common/modeset/timing/nvt_dsc_pps.c#L1319-L1382) supports 1200 and 1800 for native 4:2:2 and 4:2:0. A separate [rate conversion](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/src/common/modeset/hdmipacket/nvhdmipkt_C671.c#L99-L122) used for [both FRL fields](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/src/common/modeset/hdmipacket/nvhdmipkt_C671.c#L454-L458) caps codes 7–9 at 48 Gbit/s. A listed rate is not a measured connection speed.

For a lower link rate or a new VRR maximum with code 7, the editor requires the slice count selected by Table 7-27 to fit these limits and to be at most 12. At 3,000 MHz the table selects eight RGB slices. Each would need 375 Mpixel/s, above the conservative limit. At 4,080 MHz the table selects twelve slices at exactly 340 Mpixel/s. This application policy compares exact clocks in kHz. The driver uses integer MHz. The [boundary test](../../tests/test_signal_limits_checks.py) preserves a higher inherited clock on an unrelated edit.

**Placement.** The legacy HDMI block belongs in the first CTA extension, which can follow an EDID 1.3 block map. The Forum record follows it immediately. The SCDB physical-block-1 check and the override minimum of two data extensions come from edid-decode. [Granite River Labs](https://www.graniteriverlabs.com/zh-tw/technical-blog/edid-overview) and Linux corroborate the override location. A2 mentions §10.3.6 without reproducing its full requirements. The checker exercises counts through 255, malformed records and removal of a redundant override.

**Mixed-extension regression.** A separate bookkeeping test uses the [VESA localized-string layout](https://glenwing.github.io/docs/VESA-EEDID-LS-EXT-A.pdf#page=11), [English language code eng](https://www.loc.gov/standards/iso639-2/php/code_list.php) and the [Isle of Man numeric code 833](https://unstats.un.org/unsd/methodology/m49/overview/). The odd country value shares a byte with the language and produces `01 A0 95 C7`. This synthetic mixed document exercises the generic editor. A2 §10.3.11 restricts HDMI sink extensions separately.

These probes measure EDID storage, interpretation and selected consistency checks. They do not certify a sink, exercise a real link or establish 2.2 packet overhead, DSC negotiation, every optional 3D combination or all DisplayID profile restrictions.
