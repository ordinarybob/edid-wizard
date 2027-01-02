# Changelog

## 0.8.0

### Bottleneck diagnostics, full hardware-probing toolkit, guided limit ladder and live trial upgrades

- **Bottleneck diagnostics (`Diagnose limits` and `edid-wizard diagnose`).** Inspect a connected display or an offline EDID file to see why a resolution, refresh rate, or color depth is blocked or pruned by Linux — checking range limits, HDMI TMDS and FRL link speeds, DSC 1.2 sink capacity, DisplayPort bandwidth, and HDMI audio blanking overhead, with one-click jumps to prefilled Quick Fix tasks.
- **Expanded Quick Fix probing cards (11 guided tasks).** Added **DisplayPort & DisplayID**, **Blanking & idle power** (vertical blanking tweaks for lower idle GPU power, reduced flicker, or QFT, plus wider CVT-RB blanking), **Audio & passthrough** (strip unused audio to save HDMI bandwidth or unlock surround/Atmos), and **Guided limit ladder** (step through refresh-rate, VRR floor, or HDMI FRL/DSC trials one reversible step at a time). Upgraded **Adjust variable refresh**, **Color depth & RGB**, and **HDR & colorimetry** into two-way tools (expand VRR/FreeSync/DisplayID Adaptive-Sync and toggle HDMI gaming flags; unlock 10/12-bit color or force RGB 4:4:4; edit BT.2020/DCI-P3 colorimetry and remove Dolby Vision or HDR10+).
- **Upgraded live trials, visual checks and Probe log.** Live trials now offer opt-in automatic desktop mode switching (with full rollback across GNOME, KDE, Sway, Hyprland, and X11, including watchdog recovery), live negotiated signal refresh during the trial countdown, collapsible in-dialog visual sanity checks (1:1 chroma clarity, motion/flicker, and an 8-bit gradient banding check), and an in-session **Probe log** for reloading candidates or exporting redacted JSON metadata without raw EDID bytes or serial numbers.
- **Hardened safety, privilege isolation and CLI parity.** Tightened Polkit and root privilege boundaries (including unprivileged compositor execution and non-blocking trial rollback/F8 undo), fixed HDMI/DisplayPort telemetry and audio/color-depth edge cases, and enabled `--allow-experimental` for CLI `--plan` exports alongside bounded offline `edid-wizard diagnose` file loading.

## 0.7.1

### Automatic server shutdown when the browser window closes

- **Automatic server exit on window/tab close.** Browser-launched sessions (including launching from the desktop icon) now shut down automatically 5 seconds after the last EDID Wizard tab closes, so closing the browser window no longer leaves background `edid-wizard` processes running.
- **Safe across reloads, multiple tabs, background tabs, and active display trials.** Page reloads and closing one of several open tabs keep the server running, active live trials and installations block auto-shutdown until they complete, crashed browsers are cleaned up automatically after an idle timeout, and terminal `--no-browser` or root sessions keep manual `Ctrl+C` / **More → Stop server** control.

## 0.7.0

### Opt-in experimental hardware probing, new Quick Fix tuning cards and desktop UX fixes

- **Opt-in experimental hardware probing.** Default validation stays strict, and structural, identity, interface-type, and driver-size limits remain hard-blocked. Edits that push past a display's advertised refresh, clock, range, VRR, HDMI link, or blanking limits can now be tested on a live display, exported, or installed after explicit confirmation (`--allow-experimental` in the CLI, or a confirmation checkbox in live trial, export, and installation dialogs) — protected by the same 15-second live rollback, next-boot recovery, and 10-second boot menu failsafes.
- **Two new Quick Fix cards for probing display and link limits.** Added **Push higher refresh rate** (reduced blanking timings, optional YCbCr 4:2:0, and optional range/VRR expansion) and **HDMI link & DSC tuning** (presets to lower FRL rate and force DSC or match HDMI 2.0 TMDS, plus direct FRL, TMDS, SCDC, and DSC controls), expanding Quick Fix to a 4×2 grid.
- **Cleaner desktop launch and Polkit flow.** Fixed the brief sign-in screen flash when launching from the desktop icon, kept **Review installation** enabled when Polkit is ready even before protected files are inspected, replaced the bright orange status warning with a calm status notice when Polkit is ready, and kept verified installation status intact when switching browser tabs.

## 0.6.1

### AMD live-test fix, Ubuntu dracut detection and 10-second recovery boot menus

- **Fixed live EDID tests on AMD GPUs.** Live override trials and rollbacks now trigger an `amdgpu` display reprobe so modern Linux kernels immediately pick up and revert temporary overrides instead of timing out on cached EDID data.
- **Fixed firmware installs on newer Ubuntu releases using `dracut`.** Systems that ship a `dracut` compatibility wrapper at `update-initramfs` (such as Ubuntu 25.10 and 26.10) now select `dracut` automatically instead of failing on a missing `initramfs-tools` setup.
- **Enforced a 10-second recovery boot menu floor across bootloaders.** GRUB, `systemd-boot` (including UKI), Limine, and rEFInd now raise boot menu timeouts shorter than 10 seconds to 10 seconds while keeping longer timeouts and indefinite waits untouched (fixing rEFInd's immediate-boot vs. indefinite-wait handling and tightening Limine detection).
- **Packaging, label, and documentation cleanup.** Included the sealed Arch `PKGBUILD` in `SHA256SUMS`, aligned the minimum Flask requirement to 3.0 across native packages, and refreshed remaining UI labels and guides.

## 0.6.0

### Redesigned web editor, clearer validation and CLI ergonomics

- **Streamlined Quick fix workspace.** Redesigned the guided editor with a single-row Quick fix header, a compact status bar with expandable signal details, single-display startup auto-read, inline guided task cards with live previews, and an always-visible action bar so common changes stay clear from start to finish.
- **Unified Expert mode.** Merged the separate Fields view into Organizer with collapsible Inspector and Hex Dump panes, grouped **File** / **More** overflow menus (**Drafts** → **Saved copies**, **Cancel all** → **Clear all tab work**, separate **Back to Quick fix** button removed in favor of the top mode switcher), clearer plain-English field labels, and Undo.
- **Clearer validation and HDMI 2.1 link checks.** Separated safety blockers from profile warnings, added audio-aware HDMI 2.1 FRL and DSC 1.2 link checks, adopted nominal ±0.5 Hz refresh-rate matching by default (with an exact-Hz opt-in), and preserved a valid preferred timing when capping refresh rates.
- **Stronger safety and recovery guidance.** Improved error dialogs, Polkit refusal and permission handling, post-removal installation selection, and terminal fallback commands across live trials and startup installations.
- **Friendlier CLI and sealed Arch releases.** Added plain-English `status` and `inspect` summaries, interactive confirmations without manual hash copy-paste, `--target auto` and `--method auto`, quick-fix flags, dedicated `convert`, `repair`, `backups`, and `rehearse-recovery` commands, and automatic Arch `PKGBUILD` and `.SRCINFO` checksum sealing in releases (GitHub publishes `.SRCINFO` as `default.SRCINFO`).

## 0.5.2

### Firefox fix, clearer mode switching and connected-display selection

- **Fixed Firefox blocking every action after login.** Firefox could not read displays, open files, preview or apply edits, inspect display sources, export files, run trials, install overrides, or stop the server because the local editor sent a referrer setting that made Firefox omit the local page origin on `POST` requests. All local requests now work reliably in both Firefox and Chromium while still rejecting cross-origin requests and `Origin: null`.
- **Made switching between Quick fix and Expert mode unmistakable.** The Quick fix / Expert switcher now sits beside the app title with a clear bordered button style even when inactive, and Expert mode now includes an explicit **Back to Quick fix** button inside the main editor panel (both before and after loading a display or file). Trying to leave Expert mode with an open Add form also scrolls that form into view alongside the reminder.
- **Connected displays appear first and are selected automatically.** On multi-port GPUs, the connector dropdown now lists connected ports ahead of disconnected ones, selects the first connected port on startup, and shows a plain-English explanation if you manually try to read an empty or disconnected port.
- **Clearer messages for desktop-icon launches.** The login page and session/origin error messages now make sense whether you launched EDID Wizard from your desktop icon or a terminal, instead of always pointing to a terminal window that does not exist.
- **Live HTTP browser tests in Chromium and Firefox.** Added an automated end-to-end test suite that exercises the real loopback HTTP server with both Chromium and Firefox in CI.

## 0.5.1

### Consistent visible recovery boot menus across all bootloaders

- **Consistent 10-second visible recovery boot menu across all bootloaders.** Increased the managed boot menu pause from 5 seconds to 10 seconds (giving slower monitors and TVs plenty of time to show the menu after reboot) while keeping any longer user-configured timeout untouched. *(In 0.6.0, GRUB, `systemd-boot`/UKI, Limine, and rEFInd raise timeouts under 10 s to 10 s while leaving longer timeouts and indefinite waits untouched; `rpm-ostree` clears `menu_auto_hide` without rewriting static GRUB timeout.)*
- **Extended visible boot menu support to Fedora Workstation, UKI systems, and `rpm-ostree` (Silverblue, Kinoite, Bazzite).** Automatically unhides Fedora's hidden boot menu (`menu_auto_hide`) and sets a 10-second menu timeout on `systemd-boot` UKI configurations while a managed firmware override is active, restoring your original boot menu settings cleanly upon removal.
- **CI compatibility fix.** Isolated the systemd unit verification test from unrelated host unit deprecation warnings on newer Ubuntu runners.

## 0.5.0

### Native Linux packages, immutable systems and expanded bootloader support

- **Native Linux packages and automated releases.** Added build recipes and release packages for Debian and Ubuntu (`.deb`), Fedora, RHEL and openSUSE (`.rpm`), and Arch Linux (AUR `PKGBUILD`), alongside PyPI package metadata and automated release workflows. Installing a native package sets up the `edid-wizard` command, desktop launcher, application icon and scoped Polkit helpers automatically so one-click desktop authentication works out of the box.
- **Immutable and handheld Linux support.** Added atomic firmware persistence for `rpm-ostree` systems (such as Fedora Silverblue, Kinoite and Bazzite) using native OSTree kernel arguments, initramfs inclusion and built-in deployment rollback. Added SteamOS safe mode (for Steam Deck and similar read-only systems), which installs under `/var/opt/edid-wizard` and guides users to `systemd` or `udev` overrides so changes survive OS updates without disabling `steamos-readonly`.
- **Expanded bootloader and Secure Boot UKI support.** Added native firmware persistence for Limine and rEFInd with automatic recovery entries and visible recovery menu timeouts. Added Secure-Boot-aware Unified Kernel Image (UKI) support that keeps a paired recovery `.efi` image and rebuilds and signs via `sbctl` when local signing keys are configured, or cleanly declines unsigned UKI rebuilds and steers you to `systemd` or `udev` when Secure Boot is active without local keys.

## 0.4.0

### Desktop launch, one-click authentication and live signal readout

- **One-click desktop authentication via Polkit.** Keep the web editor unprivileged while running live display trials and startup installations directly from the browser. Live tests prompt once and cache authorization briefly (~5 minutes) in your desktop session, while startup or boot changes always ask for your password; when Polkit is not configured or unavailable, the web editor falls back to terminal `sudo` commands.
- **Direct desktop launch without a terminal window.** The desktop launcher now opens the web editor directly in your browser on an automatically selected free port (`Terminal=false`), and the web editor adds a **Stop server** button (which refuses to quit while a live trial is active).
- **Live negotiated signal readout and downgrade checks.** The web editor status bar now displays an **Active signal** readout of the current resolution, refresh rate, bit depth, color format, HDR, VRR, DSC, and link status, compares **Before vs. Active Now** during live trials to flag silent downgrades, and `edid-wizard signal` provides the same live signal telemetry on the command line.

## 0.3.3

### Display failsafes, prevention and active recovery

- **Safe-by-default live trials and single-display lockout protection.** `edid-wizard write` now defaults to a `15 s` interactive confirmation trial (`KEEP`) unless `--no-trial` or `--stage` is passed. Unsupervised `--no-trial` writes on a sole connected active local display without an SSH or serial recovery session are refused unless `--allow-single-display-unsupervised` is explicitly supplied.
- **Safe-by-default persistence and current-boot live-trial witnesses.** Both CLI `persist` and web `/api/persist` now default to automatic recovery (`--grace` on systemd hosts, or `--oneshot` for `udev` without systemd). *(In 0.6.0, non-systemd `udev` requires explicit `--oneshot` or `--no-grace`.)* Permanent installation without trial recovery (`--no-grace`) requires a current-boot live-trial confirmation witness for the exact display and candidate or explicit `--allow-untested` (with single-display protection when untested).
- **Out-of-process dead-man trial watchdog.** Live trials arm an independent watchdog process (`systemd-run` transient service in `system.slice` when available, or a detached `setsid` daemon with lowered `oom_score_adj`) before writing bytes so rollback still restores the display if the parent CLI or browser server dies from `SIGKILL`, OOM kill or compositor session teardown.
- **Compositor layout snapshot and escalating relight ladder.** Live trials capture pre-trial KMS state and desktop monitor layouts (`monitors.xml`, KScreen, XFCE `displays.xml`). On rollback, EDID Wizard restores mutated layout files, removes trial-created KScreen layouts, attempts compositor output re-enable (`gdctl`, `kscreen-doctor`, `swaymsg`, `hyprctl`, `xrandr`), and performs a safe VT bounce (`fgconsole` / `chvt`) if sysfs still shows a disabled or dark output.
- **Self-healing unattended boot recovery and Tier-2 emergency quarantine.** Boot-time `grace-revert --emergency-fallback` unwinds interrupted connector journals before Tier-1 restoration and falls back to Tier-2 quarantine (`quarantined-<connector>-<id>`) restoring native hardware EDID if a corrupted archive or validation drift blocks normal recovery. Forced connectors also clear the trial `edid_override` slot during live rollback even when `detect` is blocked.
- **Firmware Boot-1 deadline auto-reboot, Boot-2 live restoration and one-shot bootloader support.** Unconfirmed Boot-1 grace trials arm a transient confirmation deadline timer (`EDID_WIZARD_GRACE_DEADLINE_SEC`, default `180 s`; *updated to `300 s` across all non-rehearsal grace installs in 0.6.0*) that reboots into Boot-2 recovery automatically and is cancelled immediately on `confirm` or `unpersist`. Boot-2 firmware rollback pushes the restored baseline EDID live via `debugfs` when unlocked, or performs a single-shot clean reboot under kernel lockdown. Added `supports_oneshot_entry` and `arm_oneshot_recovery` adapters for GRUB (`saved` + `grub-reboot`) and `systemd-boot` (`bootctl set-oneshot`).
- **Visible non-zero bootloader recovery menu timeout.** While managed firmware EDID mappings are active, GRUB (`# BEGIN edid-wizard managed recovery menu`) and `systemd-boot` (`loader/loader.conf`) automatically enforce a 5-second visible boot menu whenever the user's configuration hides the menu or uses a zero timeout, and cleanly remove that managed block when the last EDID mapping is removed.
- **Non-DDC driver classification and Emergency Baseline Replay.** Added `inspect_connector_driver` flagging non-DDC virtual/bridge drivers (`bochs`, `bochs-drm`, `simpledrm`, `efidrm`, `vesadrm`, `offb`, `hyperv_drm`, `vkms`). During live rollback, if clearing `edid_override` leaves a connected port with a `0`-byte EDID after reprobe timeout, EDID Wizard automatically replays the captured pre-trial baseline EDID into `edid_override` to keep active video modes alive.
- **Volatile `/run/udev/rules.d` disconnect and monitor-swap guard.** Committed temporary live overrides install a volatile `/run` udev rule (`92-edid-wizard-live-<connector>.rules`) that automatically clears the temporary `debugfs` override if the monitor is disconnected or swapped to a different display identity, and vanishes automatically on reboot.
- **Immediate DRM `link_status` health checks, candidate quarantine, signal-stress gating and quiescent PHY/TCON reset.** Live activation checks `/sys/class/drm/<connector>/link_status` immediately after mode scan, triggering instant rollback, candidate quarantine (`--clear-quarantine` to re-test), and a quiescent DPMS link-down wait before relighting on `link_status=Bad`. Added physical signal-stress diagnostics (`assess_signal_stress`) rejecting newly added sub-150 us vertical blanking intervals before live activation and warning on tight (<300 us) blanking or multi-axis link+timing jumps.

## 0.3.2

### Display inspection and delivery

- Report ambiguous HDMI clock declarations and distinguish the advertised FRL maximum from negotiated rate and lane lock. A repaired rate no longer leaves a stale warning. The higher FRL selectors cannot bypass line and audio checks on a new timing.
- Keep DisplayPort base limits separate from DisplayID operation ranges. Warn even in a draft when the last tile topology is removed or the effective multi-SST stream count changes.
- Report missing or repeated EDID blocks, legacy timing headers with reserved versions, conflicting CTA scan flags and invalid group bits in product identifiers. Restrict DFP compatibility to digital EDID 1.3. Keep the gamma clearing option consistent across editors for older records.
- Preserve unsupported VTB preference bytes while moving rows or filtering other timings. Show the rate actually used alongside the original choice.
- Compare manufacturer identifiers on every retained CTA product record before activation, including embedded duplicates.
- Block activation if retained private CTA parts move out of order within one vendor’s record. Keep any nonzero data before detailed timings in older CTA revisions intact or remove it explicitly.
- Inspect HDR Vivid without rewriting it. Show raw HDR10+ indices and explain ambiguous Dolby Vision fields and AMD switching codes.
- Show readable audio rows under a contradictory NonMixed flag, while rejecting the invalid declaration for delivery. Keep DTS-HD descriptors distinct. Show the flags of DRA entries and the bytes of unknown formats before removal. Report Linux routing limits for the CTA-861.7 speaker presets and possible stereo failures when the front pair is missing.
- Distinguish DMT catalogue timing from Linux’s reduced-blanking selection, including flags carried in extension descriptors.
- Keep unreadable timing slots intact when editing other lists. Protect base timings required by a VTB extension.
- Check the channel layout Linux will receive and identify original audio rows by their complete profiles. Warn about a lost LPCM route even when another channel count still works. Flag a new stereo risk if removing a later speaker record makes an earlier mask effective.
- Check VRR limits when the maximum follows the selected mode. Treat reserved digital depth as unknown and allow unrelated interface repairs. Allow a partial repair that reduces a pre-existing DisplayID gamma conflict.
- Reject native DisplayID Type VII pass-through activation changes when stereo or 4:2:0 timings are involved. Align missing DisplayID 2.x interface-feature warnings with 4:2:0 displays, flag alternate vertical-blanking bytes on eight-byte Type X timings, and keep timings inside unsupported nested CTA wrappers visible without authorizing new live modes.

### Evidence

- Revisited the 77 original open questions. Added separate checks for specific published fields, named readers and public captures. Current HDMI, CTA and DisplayPort edition coverage remains bounded by the sources listed in each family.

## 0.3.1

### Standards and editing

- Reviewed the 157 standards entries that lacked complete evidence in 0.3.0. The family registers link each conclusion to a publication or implementation and distinguish unresolved claims. Rechecked 35 other rules that depended on restricted copies and identified the editor’s HDMI profile in its guidance.
- Preserve existing sRGB gamma values and custom DisplayID combinations. Keep newly introduced custom combinations in drafts when their required definitions cannot be verified. Track unresolved gamma references by white point and coordinates. Report every legacy DisplayID transfer record and distinguish a stored zero from missing samples.
- Preserve unknown trailing bytes on Adaptive-Sync edits and prevent the editor from inventing bytes when adding a descriptor. Show calculated limits for matching reduced-blanking timings alongside the original DisplayID range.
- Show alternate line counts and rates for the 240-line and 288-line CTA timings and list the applicable AVI pixel repetition codes without duplicating EDID entries. Distinguish a source’s choice from the variants a receiving display must accept.
- Check all legacy HDMI 3D audio descriptors against their shared channel layout. Report missing HDMI and CTA video-code partners and overlapping DisplayID alternatives on physical HDMI profiles.
- Check an entire DisplayID timing section before recommending 18-byte descriptors, including VESA bitmaps, clock precision and interlaced field limits. Avoid a 1,250 versus 1,251 line ambiguity for CTA VIC 39. Check Linux clock adjustments, minimum raster dimensions and stereo declarations in other sections. Account for the EPIE780 clock, SAM021D sync and VSC139C reduced-blanking overrides in Linux timing checks. Skip the recommendation when an override changes the signal.
- Decode DPVL 1.0 packet capabilities separately from raster modes and show the delay values at their byte positions. Edit signed Display Color Management coefficients and preserve unsupported versions.
- Calculate GTF from a field rate, line rate or pixel clock. Support borders on standard CVT, CVT-RB v1 and GTF base timings. Handle zero secondary GTF coefficients and the Linux breakpoint rules for EDID 1.3 and 1.4. Check both clocks when Linux’s 32-bit GTF calculation differs from the full calculation. Omit an inferred GTF mode if sync would start before the active picture ends, as Linux does. It no longer blocks a valid edit. Explicit timings still require usable blanking. Show the EDID 1.4 and Linux counts when borders change the effective rate. Require zero borders on direct CVT-RB2 and identify legacy interlace calculations.
- Check fixed-rate HDMI timing, audio overhead, blanking and compression separately. Compare 44 DSC timing codes with AMD’s public driver tables. Enforce the native 4:2:0 preset when the sink requires a fixed rate, including the 7 KiB minimum buffer setting for 8K at 100 Hz. Preserve the receiving display’s VESA DisplayPort record when copying resolutions. Prevent a changed compression target from inheriting approval.
- Apply the DisplayID tile rules by edition and prevent a hidden change to Linux’s single-monitor flag when removing an earlier tile. Retain unresolved compression codes without using them as evidence of support. Count a tile with an unknown revision in the section limit.
- Keep an inherited zero crossover frequency in digital DI-EXT records and warn for each affected interface and format. Reject newly introduced zero values in checked output.

### Copying and repair

- Stop a timing move, copy or ordinary dialog paste that would change the refresh rate by counting borders differently. [Paste resolution set](tests/test_interchange.py#L421-L445) also stops when a bordered base timing crosses between EDID 1.3 and 1.4. **CRU clipboard file copy…** preserves those timing bytes in a separate offline draft. Check the resulting refresh rate before reuse.
- [Copying a CTA extension or restoring a default](tests/test_interchange.py#L448-L477) checks that video preferences and native timing references still select the same signal. This also applies to **Copy to offline file…** for a single extension.
- Preserve hidden bits in HDMI audio headers, descriptors and speaker layouts on unchanged records. Require an explicit raw repair before rewriting them.
- Keep a working 4:2:0 fallback when reducing the advertised link rate. Protect a working full-rate option from being silently replaced with lower chroma resolution, even if the link limit stays the same.

## 0.3.0

### Choosing a display and reviewing changes

- **Identify displays** lists the monitor name and full connector in both editors. **Display sources** compares the current Linux EDID with a temporary override, the saved file, its recorded digest and the pre-installation backup. When a display is unplugged, you can open either verified saved copy offline.
- Mark installations for removal and undo marks before applying a change. Review removals and startup edits together. **Cancel all** discards the tab’s edits, history and marks after confirmation. It leaves running trials and installed files alone.
- Temporary trials check the previous override on every selected connector before writing. A changed display or override invalidates the review. Trial history tracks recovery separately for each connector. With the editor focused, press **F8** to undo the only pending trial, including a group trial.

### Editing and transferring EDIDs

- **Include properties** remembers the edited name, text serial and range limits when you leave them out of the EDID. Check the preview to see which descriptors fit. Both modes place range limits before name and serial. The optional CRU 1.5.3 rules rebuild the range from five limits and set the EDID 1.4 frequency flag according to whether the range fits.
- Edit the seven-character device ID in one step. Choose CRU’s exact established timing mask, or restore the original three bytes. Pick a standard resolution by size or dimensions and move it between the base list and the additional six-entry groups.
- Copy timing calculations before saving them, including when the source list is full. Both calculators support linked axis constraints. For interlaced detailed timings, you can enter line counts per field. **Paste as CRU 1.5.3** uses the destination clock precision and CRU's rules for physical image size and timing flags.
- Exchange any two eligible extension slots. Replace a populated section after reviewing what will be removed, or require an exact 128-byte transfer. VTB capacity and resets account for existing CVT codes. Standard timings can be prepared in a VTB draft before the eight base slots are filled. A required first timing can be removed from a reviewed offline draft. Restore it before checked output.
- Enter raw or repeated TV and HDMI codes, Other and Extension audio formats, legacy speaker masks and CRU colorimetry presets. You can review missing TV modes with their HDMI codes and choose a new speaker allocation while editing multichannel LPCM. HDMI controls include CRU clock defaults, compact packing, independent VRR and DSC fields and the raw DSC chunk code.
- **Tiled display layout** now offers CRU-style identifiers, positions starting at one, behavior choices, grid dimensions and bezel settings. Reopen a malformed tile for repair or select a repeated tile by position. Choose CRU’s Type I revision when starting a new DisplayID list. In DisplayID 1.x, editing only a product identifier keeps the existing layout flags. Choose CRU fields explicitly to normalize unsupported values.
- Use the optional CRU mask when transferring resolution sets from a file or another document. Indexed DAT and INF transfers can merge with the existing list or replace it, resolving missing blocks from the matching original. Partial BIN and INF exports can omit unchanged extensions. An offline CRU template can omit existing blocks, including edited ones, or reserve new default positions. A normal BIN always includes every block.
- `--copy-inf-extension` reports any retained blocks whose timing references changed. In JSON, check `copied_blocks` and `relinked_blocks` separately. Restoring a default cannot turn a DisplayID continuation into the primary section.
- Use **CRU file copy** to reproduce CRU’s selective import in a separate offline draft. The source can include a base and selected extensions. Check the unresolved slots and fields copied from the source, including HDMI addresses, before downloading. **Copy to offline file** can also transfer a single complete extension, including its HDMI address. The open document stays unchanged.
- **CRU indexed file copy…** copies the exact DAT or INF extension rows onto the working base. Missing rows stay unresolved until you choose a matching original. **CRU clipboard file copy…** uses the frozen bytes of a copied resolution set. Both save a separate offline draft.
- **Recover file** can repair block checksums, supply a missing final extension checksum, trim an oversized speaker allocation or extract one copy from two matching binary base blocks, repeated identical monitor INF documents or matching complete CRU installer slots. Review the changes and save a separate offline file. A recovered file carries no approval for a display. Drafts with unsupported codes, invalid topology or inconsistent capabilities remain ineligible for activation.

### Linux installation and recovery

- `reprobe` scans one to sixteen named connectors in a reviewed operation. Empty slots stay empty. Staged overrides share one supervised trial. A reviewed `clear-override --rescan` saves the old bytes and requests a scan without reapplying a possibly bad override. A group bypass verifies all backups before the first reset.
- `persist-model` and `unpersist-model` review installations by original manufacturer and model. Each recipient keeps its own identifying data and must pass its own checks. Use `--default-extension` to preserve selected blocks from each panel’s original. `export-model` saves both inputs and the default positions in one data file for a fresh review on the receiving system. Reopen the file offline to inspect, edit or copy its resolutions.
- Linux model matching, default restoration and recovery compare the company identifier when the device uses `CID`. The model label includes the company, for example `CID1234-12-34-56`. The CRU device ID and monitor INF still use seven characters.
- A confirmed udev one-shot can be replaced after verifying the existing installation ID, dispatcher and recovery records. A consumed or unresolved trial still requires recovery first. Replacing an active firmware override by model checks the running mapping before publication and after rebuilding the image. If the mapping disappears, the replacement stops. Check `persist-status` and any reported recovery record before rebooting.
- Startup status rechecks service enablement after reading the display. If the systemd writer is disabled during the last display check, confirmation stops and attempts to restore the trial. Check `persist-status` before retrying.
- Systemd and udev check for conflicting firmware settings during replacement, activation and confirmation. You can still remove the managed installation and clear a disconnected udev slot.
- `clear-override CONNECTOR --disconnected --dry-run` reviews a temporary override on a positively disconnected port. Confirmation saves the old bytes for offline inspection and clears the slot without a scan. The original display must be connected to restore a normal snapshot.
- `reset-all --dry-run` inventories managed installations across methods, including disconnected displays. Confirmation requires the same reviewed plan. It reports each result separately and retains backups. Incomplete ownership or recovery data blocks removal. Only displays involved in an interrupted group operation are directed to its recovery record.

## 0.2.1

### Review and delivery

- File validation now states which original or connector was checked. Comparisons separate existing warnings from those introduced by an edit. Offline drafts show why they cannot be activated. Command-line comparisons also show opaque DisplayID payload edits alongside named fields.
- The CLI can bind a temporary write, a group write or a single installation to the preview with `--review-sha256`. Group installation and removal still require a matching review.
- Linux checks the connector, effective EDID, available override data and recovery copies again before completing a change. If evidence changes mid-operation, the app reports the failure and retains recovery information.
- Activation now checks newly visible Linux signals against the original display’s scan and clock limits, even when removing a duplicate or changing the timing format exposes a mode already listed in the file.
- In unsupported CTA revisions and embedded CTA collections with unknown header bits, timings that Linux skips cannot establish support for a newly visible mode. Video codes and detailed timings Linux reads still count.
- Removing a DisplayID tile record or moving a section can expose a different tile layout or identifier to Linux DRM. The editor blocks activation in that case and still allows a valid file export.
- For HDMI, the editor now checks that all DisplayID extensions follow CTA extensions and appear in a block map or the HDMI Forum count override. These checks exclude DisplayPort. You can preserve records outside the HDMI DisplayID timing subset with an interoperability warning. Both layout and audio checks recognize HDMI-A and HDMI-B in a legacy DisplayID interface. Removing the last HDMI identifier does not relax the connected display’s requirements during activation.
- Only version 1 of HDMI Forum HF-VSDB and HF-SCDB records supplies link limits or supports individual field edits. You can inspect other versions and preserve them in an offline draft. An unsupported version in the original or candidate blocks checked export and activation.
- Linux activation checks 4:2:0 support for each CTA video code that needs it over HDMI. Modes with identical timings and different aspect ratios can need separate map entries.
- Setting the base manufacturer code to `CID` now requires a complete three-byte manufacturer ID in CTA product information or a DisplayID 2.x product identity.

### Editing and interchange

- After reading a display, compare a complete file with the same connector before applying edits to the browser copy. The original stays available for Reset. Indexed imports show which extensions were copied and which retained blocks needed updated timing references.
- **Quick fix** and **Installations** now wait for **Add** or **Cancel** when a video, audio or resolution entry is open in **Expert → Fields**. Other pending edits stay in place.
- If a CTA record fails to decode, the editor points to its block and byte before you can set refresh or color depth limits. An enabled AMD FreeSync record above version 3 or longer than 21 payload bytes blocks refresh limits only.
- Full CTA lists disable **Add** and point to the new-list control. Existing entries remain editable. **Leave unchanged** now keeps FreeSync disabled when you edit its range.
- The editor hides unsupported AMD and Dolby field controls. Dolby Vision PQ fields follow the replacement payload. The color depth wizard explains when removing Dolby Vision is required even at 12 bits per component or higher.
- The DisplayID inspector identifies legacy extension sections and warns about a missing preferred timing when the list can express one. It leaves the original bytes intact.
- DisplayID product and tile dialogs accept decimal or `0x` hexadecimal product codes. JSON plans keep integer values.
- Select a Type I or Type VII record in **DisplayID timing list** to clear or reset just that list. Choose **All detailed resolutions** to work on the entire section.
- Added a reviewed conversion between eligible DisplayID 1.2 and 2.0 sections. The editor asks for panel details that the old section cannot supply.
- Copying display data keeps recognized Microsoft display records with their original recipient. Addressed CRU DAT files can describe complete missing extension blocks for explicit resolution.
- Filtering and copying CTA timings keep preferences and color support attached to the intended record, including identical timings in different blocks. Ambiguous transfers stop before editing.
- Detailed timing dialogs recover the stored refresh rate and honor the selected frequency control during edits. Switching from an automatic timing to manual preserves the requested rate. Both browser calculators start with the back porch fixed on each axis and remember separate progressive and interlaced rates during geometry edits. Repositioning a mode within the same format keeps its exact clock. **Paste here** retains the destination’s stereo setting and recalculates the DisplayID picture aspect only when the active dimensions change. The viewer highlights actual byte positions across empty timing slots.
- Windows monitor INF imports follow continued registry lines and distinguish entries to add from entries to delete. Unchanged audio descriptors keep their original bits.
- **Use CRU defaults** fills the visible fields when adding a supported CTA audio format. DRA has no CRU preset. Existing descriptors and saved plans stay unchanged.
- In **Fields**, switching audio codecs clears the previous codec’s flags and excludes unavailable sample rates. MPEG-H activation allows a lower level or a single profile from a pair when one original descriptor covers the complete selection.
- Reordering speaker locations keeps inherited bits with each unchanged row. Room configuration edits can keep or clear existing reserved speaker bits. The CTA menu loads existing room dimensions and speaker rows. Select repeated records individually.
- HDR minimum luminance uses the encoded peak for both joint and separate edits. **Adjust HDR** preserves an untouched frame-average code.
- **Fields**, the **HDMI latency** dialog and `set_hdmi_latency` plans distinguish unknown latency, zero delay and unsupported signals.
- The editor explains which HDMI features are cleared when you turn off variable refresh, including Cinema VRR and Quick Media Switching.
- Turning off HDMI DSC clears its format flags, link rate, slice selector and chunk code while preserving Quick Media Switching. In **Fields**, switching DSC back on before applying restores pending edits. Enabling DSC shows a stored chunk code of zero as 1 KiB and leaves an absent field blank. New DSC declarations require nonzero main and DSC FRL rates and a nonzero slice selector.
- HDMI resolution rows show their corresponding TV modes. Add, edit, move or remove individual codes, or edit the complete list.
- Expert and ordered plans can reproduce all 256 HDMI clock codes with explicit offline consent. The regular limits and comparisons with the display still apply to a checked export or activation.

### Linux trials and recovery

- A kept trial records what Linux reported at confirmation. Check the current EDID and staged override separately from Trial history. `restore-override --dry-run` previews recovery from a backup pair and returns a digest for a matching confirmation.
- Live previews include any readable staged override. The command shows when it can authorize only an empty slot. A trial rechecks unchanged displays before it reports restoration. Before sending an override or restoring a previous one, EDID Wizard reads the Linux display property after driver discovery and checks ownership of the override slot last. Recovery distinguishes an interrupted reset from an attempted payload.
- The CLI and browser now explain both steps of a one-shot udev trial. `persist --method udev --oneshot --confirm` starts it immediately. A separate `confirm` on the same boot keeps the rule across reboots. For this boot only, verify the picture and EDID, reboot without confirming, then remove the used trial.
- The CLI checks every installation result before offering confirmation or removal commands, including verification that a one-shot trial took effect. For an incomplete or unverified result, it shows available recovery details and directs you to `persist-status`. On a failed group request it lists requested removals alongside the new installations, preserving the original exit status and any rollback warning.
- Firmware previews include the selected kernel, early images and every rebuild target. A changed boot plan invalidates a reviewed installation.
- Firmware checks use the active loader identified by EFI or `bootctl status`. Even partial output after an error or timeout can rule out GRUB when it names a competing loader. Selecting systemd-boot requires EFI identification or a successful status check.
- Interrupted firmware work on a disconnected monitor stays visible and blocks competing changes to shared images. Rebuilds check the mappings, registrations, effective firmware and recovery entries of other displays.
- Confirmation checks trial ownership and boot evidence again after service queries. Status explains when a one-shot trial was already consumed. Before completing an installation, the app rechecks the writer and recovery services after reading every display in the group. Reload recovery verifies the restored files and their ownership.

### Packaging

- Package builds now select their JSON data explicitly.

## 0.2.0

### Editing and interchange

- Added **Quick fix** for refresh limits, VRR, custom resolutions, color depth and HDR. **Expert** organizes timing lists, extensions, records and individual fields. Both show proposed changes before applying them to the browser copy.
- Added ordered JSON plans, a machine-readable catalog, detailed and compact timings, block maps, VTB-EXT, multiple CTA and DisplayID sections, embedded CTA collections and position-aware record editing.
- Kept misplaced DisplayID records visible for repair. Normal export and activation check the record against its own section version.
- Expanded HDMI, HDMI Forum, FreeSync, Dolby, audio, HDR, 4:2:0, speaker and vendor controls. Corrected rate, clock, brightness and compression units.
- Added binary and text interchange, monitor INF data, read-only extraction from supported CRU installers and resolution copying that preserves local display identity.
- Added **Resolve defaults** and `modify --resolve-defaults` to fill omitted CRU extension blocks from a matching original and show which positions were restored.
- Added occurrence-aware field comparisons and exact byte differences. Separated normal file export, explicit offline drafts and validation against a connected display.
- Added **Copy resolution set** and **Paste resolution set** to transfer a reviewed snapshot between displays in the same browser tab.
- Kept copied detailed timing geometry across loads in the same tab. Conversions between DisplayID Type I and Type VII now show the destination clock before applying.
- Added independent display drafts, selective list resets, cross-display extension copying and manual codes in offline drafts. Verified timing calculations and file transfers against CRU 1.5.3.
- Added localized strings, display information limits and VESA standard timing pairs. Damaged entries no longer hide later valid modes in the same list.
- Added **Reset block** after a change of extension format. Reset follows the original extension through moves and block-map changes, preserves sibling edits and checks links to other blocks. New extensions have no original block to restore.
- Added **Save original** and `read --raw` for byte-exact inspection copies. UTF-8 plans keep their text when piped into the CLI.
- Added a timing clipboard inside the open calculator, reversible whole-list conversions for CTA 4:2:0 and a combined review for extension-only INF or DAT imports.
- Updated Quick fix to release the controls when a preview is cancelled, explain exact refresh requests and report affected input depths.

- Added destination choices for CTA video, audio and DisplayID timing lists. Individual 4:2:0-only entries can be edited, moved and removed without rebuilding the whole list.
- Added per-descriptor restores, recovery of deleted independent CTA lists and explicit offline controls for unassigned video codes, unsupported audio bytes and reserved colorimetry fields.
- Added optional CRU default extension positions to DAT, TXT and CSV export. The editor reconstructs the complete file against the original and verifies every byte before saving.
- Preserved the current calculation when changing the timing input between clock, horizontal frequency and refresh rate. Updated the interlace conversion and repeated-toggle behavior in both timing editors.
- Corrected the preferred timing scan label. Zero inherits the CE or IT policy. The same code on a CE or IT field means unsupported.

### Standards and compatibility

- Protected the first effective speaker allocation and Dolby Vision profile when duplicates disagree. Linux may read physical CTA blocks before embedded ones. Both orders are checked where applicable.
- Checked exact variable refresh limits against link capacity, fractional rates and modes Linux can infer. A reopened document cannot justify a new limit solely by listing it.
- Kept DisplayID 2.x product identification in its required section. New opaque CTA vendor duplicates and undersized 3D LPCM declarations fail checked delivery.
- Added a [public reference library](standards/README.md) with source and rule indexes, numerical examples and offline checks against both the checkout and the installed package.
- Aligned reduced blanking, detailed timing references, block maps and mixed DisplayID generations with the editions documented in the library. The separate CRU presets retain CRU's rounding behavior.
- Required a stereo interface for new native DisplayID stereo declarations. Linux activation also checks the original stereo format for each timing, including embedded CTA timings and detailed EDID timings.
- Added the native DisplayID Type X 300 µs option for CVT-RB2, restricted the controls by formula and carrier, and checked alternate blanking against the original display before activation.
- Added per-field editing and clearing for the DisplayID SDR brightness range, highlighted individual source bytes and checked native and SDR limits separately against the original panel.
- Checked DisplayID range and interface flags, audio rates and CTA restrictions on 4:2:0 modes across extension boundaries.
- Corrected HDMI clock intervals and compression limits. Added checks for conflicting product identification, localized text and duplicate CTA declarations.

- Checked HDR minimum luminance against the quantized peak, HDMI stereo and format references against their actual modes, and fractional DRM clock partners against both ends of the display range.
- Distinguished driver-specific warnings for narrow variable refresh ranges from the checks that govern export and activation.
- Accounted for different driver interpretations of HDMI DSC slice code 7. Only the display’s uncompressed link can justify a new HDMI timing.

### Linux and recovery

- Excluded card property updates from udev hotplug requests. An observed unplug releases a matching managed override only after checking its owner and saved bytes.
- Unified trial boot checks for status, confirmation, group removal and automatic recovery. A malformed marker or a trial recorded on the installation boot now reports an incomplete installation.
- Checked the HDMI bandwidth of Type VII timings that become visible to Linux when copied or moved from CTA into native DisplayID. A file can pass export while the new mode blocks activation.
- Protected the Linux non-desktop designation of headsets and specialized displays. Changes to that designation remain available for offline editing.
- Checked SDR settings against every declared native brightness limit, checked fractional rates against the 4:2:0 interface minimum and counted repeated opaque data blocks before activation.
- Kept trial controls available when personal and administrator editors run on different ports in the same browser.
- Kept existing warnings distinct from newly introduced issues when records move or a range violation improves.
- Checked Linux’s 1152 × 864 timing substitution and the 16-block override limit on the NVIDIA proprietary driver and `amdgpu`.
- Added timed live trials, explicit staging, active DRM readback, exact prior-override snapshots and recovery commands.
- Added one guarded mode scan for each explicit live write, including a write that matches an earlier staged override. Documented the [Linux 6.1 Bochs recovery limit](TROUBLESHOOTING.md#undo-a-temporary-override).
- Updated `override-status` to report the stored override separately when a connected display returns an empty EDID. The text and JSON results explain why the override is inactive.
- Added verified firmware, systemd and udev configurations, connector ownership records, boot trials, one-shot application, post-boot verification and removal by installation ID.
- Added checks for selected kernel support, actual image targets and firmware bytes, including removal. Preserved shared mappings and recovery state on failures.
- Added authenticated local web sessions, reviewed delivery, installation status, recovery actions and local opt-in action recording.
- The administrator GUI prints a private link to an interactive terminal. Open it in an ordinary browser. Use `gui --no-browser` for this workflow as an ordinary user.
- Accounted for Linux variable refresh ranges on DisplayPort and eDP. The editor flags conflicts between fixed modes and requested limits.
- Added timed group trials through **Drafts** and `write-group`. The app protects the previous state of each connector and rechecks all active EDIDs before keeping a group.
- Added **Check next-boot trial** and `persist-group` to stage new systemd installations and replacements together. Use `--replace CONNECTOR INSTALLATION_ID` for each replacement in both CLI steps. A failed installation attempts to undo every member. Each display has a separate ID, backup and recovery decision after restart.
- Added **Combine with removals** and `persist-group --remove` for a single reviewed systemd operation across 2 to 16 displays. Removals keep backups and end pending trials on the selected connectors.
- Verified service removal and recovery on Debian 12 when an absent service returns an empty status. A failed status request alone never proves removal.
- Added **Reset** in detailed timing dialogs. The editor can remove an unassigned TV code by exact slot and hides the HDMI list reset when the original codes require whole-block restoration.
- Added **Review removal** and `unpersist-group` for multiple saved systemd overrides, including unplugged displays. The review covers installation IDs, startup services and trial state. Removal keeps backups and leaves active displays alone.
- Checked connector identity across extended DRM card numbers and verified the firmware file selected by the kernel search order.
- Required connected status for normal Linux reads. The diagnostic `--raw` option can still capture cached data.
- Rechecked firmware search order, active debugfs overrides and the running DRM parameter before accepting a managed installation.
- Added checks for Linux-generated timing rates, video-dependent HDMI VRR maxima and matching CVT-RB3 timings for DisplayID Adaptive-Sync.
- Added validation of recovery archives and absolute administrator command paths. A failed journal commit triggers recovery checks. Rollback preserves intervening file changes and verifies service registrations.
- Verified that a pending replacement can restore the saved files, service setting and original firmware tools. A udev helper that can no longer run cannot pass the active installation checks. Recovery stops if a file’s permissions have changed.
- Kept video references attached to their original modes when moving, deleting or resetting CTA records or entire extensions. Edits that would silently change a retained 4:2:0 map or 3D assignment are refused.
- Prevented false activation reports when the display or staged override changes between reads.
- Verified boot rollback copies byte for byte, even when file sizes match.
- Preserved completed trial results when refusing a duplicate request in the web editor.

### Packaging and upgrades

- The CLI and `python -m edid_wizard` use the same command set. The GUI extra includes Flask and the distribution includes templates, scripts, styles and icons.
- File outputs require a new path. Use full DRM connector names. Confirming, verifying or removing an installation requires its current ID.
- Check `persist-status` before upgrading an existing override. A legacy or manually created file without ownership metadata requires reconciliation before replacement. Keep the original backups and boot environment available until recovery is complete.
- Added isolated release, browser, mutation and disposable Linux distribution checks. See [Contributing](CONTRIBUTING.md).

## 0.1.0 — 2026-03-10

Initial release with base EDID, CTA and DisplayID inspection, HDMI field edits, Linux connector access, file backups and an interactive editor.
