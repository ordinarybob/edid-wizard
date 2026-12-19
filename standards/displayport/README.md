# DisplayPort declarations in EDID

[Source editions](sources.csv) · [Field rules](rules.csv) · [Monitor range examples](ranges.csv)

A DisplayPort monitor can put a Type VII timing in one DisplayID section and the compression target in another. EDID Wizard connects these declarations before an edit can become a new export or a device change. Removing the only target still fails if the removed block also supplied the only evidence of DisplayPort. Two conflicting targets give no unique answer. Existing inconsistencies remain visible for inspection.

The [VESA DisplayID 2.1a text](https://vesa.box.com/v/VESADisplayID) specifies the organization record in Appendix B. In a revision-zero record the payload `3A 02 92 81 00 0A 0F` identifies an external DisplayPort receiver. Unspecified RGB uses the native color space, there is one stream and the compression target is 10.9375 bits per pixel. Byte order matters. The same order does not apply to every CTA vendor identifier.

The printed entry for the integer portion starts with a zero before describing a range of 8 through 16. The checker treats those nine integers and all 16 fractions as numerical targets. It preserves an all-zero pair as unresolved. It rejects reserved bits and other out-of-range values. This decision is recorded as partial pending clarification of the zero entry.

Run `python3 -I -B standards/displayport/check.py .` from the source root. It checks all 65,536 control pairs, all 65,536 target pairs, ten range examples and 48 DSC comparisons of complete EDIDs, plus six multi-SST transitions. The tests include revision 1 and 2 Type VII descriptors, embedded and external ports, removal, reversal of the organization code and conflicting targets.

## What a rating tells you

[VESA’s DisplayPort 2.1 certification criteria](https://compliance.vesa.org/) require HBR2 or faster, DSC and at least one additional feature from a list. A certified product may meet that last condition through a repeater or Panel Replay. A version number alone cannot confirm UHBR, Adaptive-Sync packets or the range of a panel.

The [2023 logo tests, Table 2-1](https://vesa.org/wp-content/uploads/2023/05/Adaptive-Sync-Display-CTS-r1.1.pdf#page=22), include fractional refresh rates such as 59.94 Hz. They constrain changes in frame duration during flicker and jitter measurements when the display supplies nonzero tolerances. This limit does not apply to their frame-drop tests. The offline check decodes 8.5 ms and 9.75 ms in both directions to catch swapped fields. The [2024 programme update](https://vesa.org/featured-articles/vesa-updates-adaptive-sync-display-standard-with-new-dual-mode-support/) describes testing for dual-mode and overclocked ratings. Those ratings require testing the panel.

## Limits of an EDID read

[Adaptive-Sync Display CTS §6.2](https://vesa.org/wp-content/uploads/2023/05/Adaptive-Sync-Display-CTS-r1.1.pdf#page=46) uses the refresh range reported by the display. DisplayPort 2.0 Appendix K also requires a separate receiver capability for the source to vary the timing. The receiver advertises it through DPCD, the DisplayPort configuration registers. Editing a range leaves those registers untouched.

[Linux 6.19 on Intel i915](https://github.com/torvalds/linux/blob/v6.19/drivers/gpu/drm/i915/display/intel_vrr.c#L22-L64) and [amdgpu at 2687c848e578](https://codebrowser.dev/linux/linux/drivers/gpu/drm/amd/display/amdgpu_dm/amdgpu_dm.c.html#13232) both check for a range wider than 10 Hz. For example, 51–61 Hz fails that test. A range of 51–62 Hz clears this one check, but the GPU, the receiver, embedded panel settings and link topology can still prevent variable refresh. When a user narrows a range, review flags this driver check separately from the checks for safe export and activation. For FreeSync over HDMI, the cited AMD driver checks the range in the AMD block. This test does not establish a minimum span for HDMI Forum VRR.

Linux v6.19 reads monitor range limits separately from link capabilities. The kernel's multi-SST parser also expects the shorter five-byte organization record. Its [source](https://github.com/torvalds/linux/blob/v6.19/drivers/gpu/drm/drm_edid.c) and [record definition](https://github.com/torvalds/linux/blob/v6.19/drivers/gpu/drm/drm_displayid_internal.h) explain why a driver can skip a valid extended declaration.

For a digital EDID 1.4, [DRM](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_edid.c.html#6530) uses the last five-byte VESA record to compute pixel overlap. A seven-byte record leaves that value alone. With two eDP links enabled, [i915](https://codebrowser.dev/linux/linux/drivers/gpu/drm/i915/display/intel_dp.c.html#4368) turns a 1920-pixel stream with eight pixels of overlap into 3824 active pixels. Removing the overlap would produce 3840 instead. The editor allows file export but blocks activation if this value changes. The example does not establish the actual number of links on a panel.

Lane count, receiver capability registers, link training, cable support and DSC negotiation require other evidence. See the [Linux DPCD helpers](https://docs.kernel.org/6.19/gpu/drm-kms-helpers.html) and [VESA distribution information](https://vesa.org/vesa-standards/). The checks do not certify a physical link or claim access to current DP and eDP standards.
