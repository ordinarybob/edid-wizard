# Changelog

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
