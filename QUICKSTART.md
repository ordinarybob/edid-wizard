# Quick start

[Install EDID Wizard 0.8.0](INSTALL.md) first. If you installed a native `.deb`, `.rpm` or Arch package, the `edid-wizard` command (`/usr/bin/edid-wizard`), desktop launcher and Polkit desktop authentication are already set up. If you installed a wheel or source copy, use your virtual environment or administrator path (on SteamOS, `/var/opt/edid-wizard/bin/edid-wizard` with `--method systemd` or `--method udev`). You can inspect, edit and export files without administrator privileges. If you only want to learn the editor, open `fixtures/lg-g4-oled.bin` and stop after exporting. Use your own display’s EDID for every hardware operation.

## Save the original

Choose **Identify displays** in Quick fix or Expert. Each readable entry shows the full DRM connector, the three-letter manufacturer code and four-digit hexadecimal model number, and the monitor name when available. Use the connector to distinguish identical models. Entries can report **EDID unavailable**, **Disconnected**, or a read/permission error. Identification leaves the open document in place.

On a single-display setup, the editor automatically selects and reads the display on startup. Otherwise select the intended connector in Quick fix's **Display or file** card (or the top bar in Expert) and choose **Read display**. A different EDID since identification requires a new identification and read. In **File → Save original**, choose **Download original**. The file `edid-original.bin` contains the original EDID bytes with no browser edits. Keep it private. Changing the numeric serial with `modify --serial` leaves text descriptors and extension identifiers intact. If you started from a file, this saves its decoded EDID as a binary. Use the downloaded path in place of `$HOME/original.bin` below.

For a terminal read, start with the following commands in Bash.

```bash
edid-wizard list
edid-wizard status
edid-wizard signal
```

`list` includes DRM connectors that lack a readable EDID. `status` summarizes connected displays and shows `ERROR` rows for damaged or unreadable connected EDIDs (while skipping disconnected ports and empty EDIDs). For an `ERROR` or missing row, check the connection or [save a diagnostic copy](TROUBLESHOOTING.md#save-a-display-that-fails-validation). `edid-wizard signal` (or `edid-wizard signal card1-HDMI-A-1`) reports the live negotiated display signal (resolution, refresh rate, bit depth, color format, HDR, variable refresh rate / VRR, Display Stream Compression / DSC and link status); in the web editor, check the **Active signal** strip in the status bar. To check why a resolution, refresh rate, or color depth is blocked or pruned (dropped or hidden by the Linux graphics driver), run `edid-wizard diagnose [target] [--mode WxH@HZ] [--bpc 8|10|12] [--json]` on a connected display or offline EDID file, or open **Diagnose limits** in the web editor after reading a display or opening a file (via Quick fix's **Diagnose limits**, the live **Active signal** strip when connected, or Expert mode's **More → Diagnose limits**). Live cable and DSC telemetry needs Linux debugfs read permissions: if hardware details are reported as restricted, use **Read hardware link details** in the **Active signal** strip and re-run **Diagnose limits**, or run `sudo edid-wizard diagnose` in a terminal. Add `--json` to data or action CLI subcommands (excluding `gui` and internal hooks) for structured output.

In `status`, the HDMI column identifies the declared vendor block (VSDB) and any HDMI Forum block (HF-VSDB or HF-SCDB). These labels do not establish the negotiated HDMI version. Fixed Rate Link (FRL, HDMI 2.1 link speeds) and DSC describe the HDMI Forum data. The VRR column labels the source of each reported interval. **DP range** is the range Linux can use for DisplayPort refresh control when the driver and display support it. A question mark means the data could not be resolved. Use `inspect` to see the details.

Select the full connector name from the list. Replace `card1-HDMI-A-1` below throughout this guide. Keep a separate original for each physical display.

```bash
port=card1-HDMI-A-1
edid-wizard persist-status "$port"
edid-wizard read "$port" -o "$HOME/original.bin" --confirm
edid-wizard inspect "$HOME/original.bin"
```

**Read returns the EDID Linux currently exposes.** An existing override can already be in effect. Resolve any existing installation or temporary override before treating this file as the factory data. If status reports restricted access, check again with the [administrator CLI](INSTALL.md#administrator-installation). Outputs require new paths.

If the display reports data that fails validation, investigate the original before testing changes.

### Compare display sources

Select the connector and choose **File → Display sources**. The check leaves the editor unchanged. Use the SHA-256 values to tell the copies apart.

| Source | What the bytes represent |
| --- | --- |
| Current DRM EDID | The property Linux currently reports on that connector. A match alone cannot verify the picture. |
| Temporary override | Bytes in the driver's override slot. A staged override can differ from the DRM property. **Open temporary copy offline** rechecks the selected digest before opening it. |
| Startup installation | The stored file and its activation status. If the file differs from its recorded digest, **Installation record** shows the expected digest separately. |
| Before installation | The verified backup from before the managed installation. It can already include an older override. |

For a disconnected display, open **Installations** and choose its full connector name. If a trial or recovery is pending, the same button shows the pending count and **Manage**. **Open saved copy offline** loads the installed EDID. **Open pre-install copy offline** loads the verified earlier EDID. Resolve pending trials or interrupted changes first. Both commands recheck the installation ID and bytes. An offline copy can be edited or exported. Read the connected display again before testing or installing an edit.

## Make a change

Run `edid-wizard gui`. In **Quick fix**, choose the same connector and **Read display** inside **Display or file** (single-display setups read automatically on launch), or choose **Open file** to work on an offline EDID file. Once a display or file is loaded, you can optionally run **Diagnose limits** (from **Display or file**, from the live **Active signal** strip when connected, or from Expert mode's **More → Diagnose limits** — or run `edid-wizard diagnose` from a terminal at any time) to inspect link bandwidth, blanking, and modes pruned (dropped or hidden) by the Linux graphics driver first. Live cable and DSC checks need Linux debugfs read permissions; if hardware telemetry is reported as restricted, use **Read hardware link details** in the **Active signal** strip and re-run **Diagnose limits**, or run `sudo edid-wizard diagnose` in a terminal.

Next, pick a Quick fix card under **Choose a change**: **Limit refresh rate**, **Adjust variable refresh** (narrow, widen, or turn off VRR and toggle HDMI gaming flags), **Add or replace a resolution**, **Color depth & RGB** (cap color depth, unlock 10/12-bit color, or force full RGB 4:4:4), **Push higher refresh rate** (try higher refresh rates with reduced blanking — such as Coordinated Video Timings Reduced Blanking v2, CVT-RB2 — optional 4:2:0, and wider limits), **HDMI link & DSC tuning** (adjust HDMI Fixed Rate Link / FRL or legacy TMDS clock caps and Display Stream Compression / DSC), **DisplayPort & DisplayID**, **Blanking & idle power** (adjust vertical blanking for lower idle GPU power, less flicker, or Quick Frame Transport / QFT), **HDR & colorimetry** (edit HDR10/HLG and BT.2020/DCI-P3 color spaces, or remove Dolby Vision or HDR10+), **Audio & passthrough** (strip unused audio to save HDMI bandwidth or unlock 5.1/7.1/Atmos), or **Guided limit ladder** (step through refresh rate, VRR floor, or HDMI speed and DSC trials one at a time). Default validation stays within the display’s advertised limits; to probe beyond them under the same timed live rollback and next-boot recovery failsafes, confirm the experimental option in the live test, export, or installation dialog (or pass `--allow-experimental` in the CLI).

For **Add or replace a resolution**, set **Active image** and **Timing method** first (expand **Advanced** to choose **Timing list** and **Placement** — append, insert or replace — or **Link axis constraints** under **Manual**). Check how much room the list has before adding a mode.

1. Each Quick fix task previews changes live inline; inspect the modes, warnings and changed bytes (or **Preview full diff**), then choose **Apply to browser copy** (in Expert dialogs, use **Review changes → Apply changes**). **Reset** returns to the original read. **More → History** keeps up to ten changes for the current document. If a replacement file fails to open, the previous offline file and its history stay available. A failed display read clears the binding.
2. Choose **Export file** in the Quick fix bottom bar (or **File → Export file** in Expert). Select **Binary (.bin)**, check the comparison and choose **Download**. Save `edid-modified.bin` as `$HOME/candidate.bin` or use its actual path below. Keep the original separate. If only an offline draft is available, stop here.

**Cancel** in a review closes that dialog and leaves the current saved copies in place. **Reset** affects the open edit. To discard all work in this tab, choose **More → Clear all tab work** (shown only when tab work exists), check the counts and confirm. This clears saved copies, edit history, copied timings, resolution sets, extension blocks and removal marks. Export anything you want to keep first. **Keep editing** or Escape leaves everything in place. Use the trial's own Undo action for an active display test.

To reuse a timing, open **Expert → Resolutions**. Choose **More… → Copy** on a saved row, or **Copy timing** inside an edit dialog and then **Cancel**. Choose the destination block and open **Edit** or **+ Add**. Select **Paste timing** or **Paste with CRU metadata**. Check the [differences in image size, aspect and flags](STANDARDS.md#copy-a-detailed-resolution) before applying.

For name, serial or range changes, choose **Expert → Resolutions → Display properties**, expand **Four descriptor slots**, and choose **Include properties…**. Review which values fit before applying. [Property selection](STANDARDS.md#choose-which-properties-to-include) explains how to bring back excluded values.

Under **Expert → Extensions**, open **Block actions…** (or a block's **More…** menu) to swap positions (**Swap with…**), [change its type](STANDARDS.md#swap-or-replace-an-extension) (choosing which records to keep), or **Replace with empty…** to clear the entire block. Review the loss before applying.

In **Expert → All modes**, locate the detailed timing and choose **Edit** directly, or choose **Jump to block** to open its block in **Resolutions**. Toggle **Inspector** or **Hex dump** in the Expert panel bar to inspect the parsed structure or raw bytes alongside the editor. In the timing dialog, set **Calculation** to **Manual** and **Calculate from** to **Pixel clock (kHz)**, enter the clock and choose **Review changes**.

Check the resulting rate and changed bytes, then choose **Apply changes** and **Export**. For quick terminal edits without writing a JSON plan, `modify` supports `--cap-refresh`, `--vrr-goal`, `--limit-color-depth`, and automatic placement and formula selection (`--target auto --method auto`). Use `edid-wizard convert` to change file formats and `edid-wizard repair` to build offline repair drafts from damaged files. For records that refer to other modes, choose **Block actions… → List… → Reset list** and review the linked modes together. [Editing and standards](STANDARDS.md) includes working file examples, byte limits and ordered CLI plans.

```bash
edid-wizard modify "$HOME/original.bin" --cap-refresh 120 -o "$HOME/capped.bin" --dry-run
edid-wizard modify "$HOME/original.bin" --vrr-goal 48 120 -o "$HOME/vrr.bin" --dry-run
edid-wizard modify "$HOME/original.bin" --limit-color-depth 8 -o "$HOME/depth.bin" --dry-run
edid-wizard modify "$HOME/original.bin" --add-resolution 2560x1440@120 --target auto --method auto -o "$HOME/mode.bin" --dry-run
edid-wizard convert "$HOME/candidate.bin" -o "$HOME/candidate.inf" --output-format inf --confirm
# For a damaged file with bad checksums: edid-wizard repair damaged.bin --repair-checksums -o repaired.bin --dry-run
```

**Review a file for this display.** After **Read display**, save your original. If you have edits, save them and choose **Reset**. In **File**, choose **Review file for display**, select a complete EDID and choose **Compare file**. If the fresh display read differs, read the display again and restart the comparison.

Check the connector, warnings, differences and SHA-256 hashes. The hashes cover the display read and the decoded EDID. A text file's own hash will differ.

- **Apply changes** updates only the browser copy.
- **Keep as offline draft** keeps the edit in the browser with display testing blocked.
- Identical EDID bytes show **No pending changes to apply.** There is no apply button.

**Open file** loads a separate offline document. An offline file can be edited and exported. Testing or installing from the browser requires a current connector read. If a port is unplugged or its status is unknown, the editor cannot use cached bytes as a current read. Changing the selector invalidates the previous target. Read it again before making device changes.

**Keep offline drafts separate.** Use **Save an offline draft** or `modify --draft` for work in progress. The CLI reports `can_activate` as false for an explicit draft, even when the same bytes pass ordinary export checks. The file itself carries no draft or approval marker. Before testing a change, export a regular copy and check it against your display.

## Check the saved bytes

```bash
edid-wizard diff "$HOME/original.bin" "$HOME/candidate.bin"
edid-wizard validate "$HOME/candidate.bin" --original "$HOME/original.bin"
edid-wizard validate "$HOME/candidate.bin" --connector "$port"
```

Read the scope beside `PASS` or `FAIL`. Each check leaves the display unchanged.

| Command | What it checks |
| --- | --- |
| `validate FILE` | File export rules using the file itself as the baseline. It has no independent evidence of the display's capabilities. |
| `validate FILE --original ORIGINAL` | File export rules against your saved original. This works offline and allows identity edits. |
| `validate FILE --connector PORT` | Compatibility with the EDID Linux reports now, including display identity, advertised limits and driver size restrictions. |

A comparison labels existing and new warnings separately. With `--json`, look for `scope`, `issues` and `warnings`. The `existing_warnings` and `new_warnings` lists appear when a comparison is available. Investigate warnings and unexpected differences even after a pass. A pass cannot certify standards compliance or guarantee a visible picture. If the connector check fails, stop before a live trial.

**Replacing a systemd or udev installation?** The connector check uses the EDID Linux reports now. An active override can hide a capability you want to restore. If that explains the failure, check the installation ID and use the [boot trial preview](#configure-a-boot-trial) with the same method or a [systemd group preview](#stage-several-displays-for-the-next-boot) with `--replace`. The preview can verify a replacement against the saved original. Stop if it fails.

## Test on a display

Have a second working output, console or remote session available. A valid timing can still produce a blank picture. Allow for a reboot if undo fails. On the [Linux 6.1 Bochs test display](TROUBLESHOOTING.md#undo-a-temporary-override), clearing the override did not reliably restore the original EDID until reboot. The examples below use a [root-owned installation](INSTALL.md#administrator-installation) at `/opt/edid-wizard`. Substitute `/usr/bin/edid-wizard` for a native `.deb`/`.rpm`/Arch package, `/var/opt/edid-wizard/bin/edid-wizard` on SteamOS, or your administrator’s executable path if it differs.

**Check the active mode.** Linux can report the edited EDID while the desktop still uses the old mode. Open display settings before starting and allow enough time to test the change. During the trial, select the intended resolution and refresh rate on the correct output. Check that both stay active and the picture stays stable. For a refresh cap, check that the modes you meant to remove are gone.

When [Polkit desktop authentication](INSTALL.md#one-click-desktop-authentication-polkit) is configured, you can run **Test on display** directly from your standard user web session (live trials prompt once and fall back to terminal `sudo` commands if unconfigured or unavailable). In **Expert**, **Test on display** and **Install** sit in the top header action bar. Otherwise, use an [administrator web session](INSTALL.md#optional-administrator-web-session), read the connector, review your edit again and apply it to the browser copy.

1. Choose **Test on display**. Check the connector, proposed EDID hash and existing override. If the browser cannot read the override, the trial requires an empty slot. Set the timer to 1–120 seconds. It defaults to 15. Optionally enable automatic compositor mode switching so the desktop switches to your target mode as the trial begins.
2. Choose **Start trial** to apply the temporary override. Record the backup path. Closing the dialog leaves the timer running.
3. Review the live trial **Before** / **Active now** signal comparison (updated automatically via live signal polling) and check your desktop display settings. You can also expand **Visual checks** for a 1:1 chroma clarity check (4:4:4 vs. subsampled 4:2:2/4:2:0), a motion/flicker bar, and an 8-bit browser gradient check for spotting coarse banding or crushed shadows — because a browser 2D canvas is 8-bit, verify real 10- or 12-bit wire depth in the **Active now** hardware signal readout above. Choose **Keep** only after confirming the negotiated mode, bit depth, color format, HDR, VRR, DSC and link status stay as expected. (After keeping, **Restore and continue to install** returns to the original and opens installation review.) If the mode is missing or you cannot finish the check, choose **Undo now**. If the screen goes blank, press **F8** while this tab has focus or let the timer expire. During a countdown, F8 requests undo even after you close the dialog. The shortcut requires a single active trial and has no effect on a trial you kept. Keep the server running until it reports the outcome.

After **Keep**, choose **Trial history → Check current state** to compare the trial with the EDID Linux reports now and the override waiting in the slot. These can differ after a reconnect or another change. Open the in-session **Probe log** (from the Quick fix bottom bar or **More → Probe log**) to review tested edits, live signal snapshots, and trial outcomes from this session. **Probe log → Export JSON** exports trial metadata and SHA-256 hashes only — raw EDID bytes and display serial numbers are stripped from exported files and kept strictly in browser tab memory for **Load copy** (and cleared when you close or reload the tab).

In the same session, choose **Review restore** under the affected display to check and restore its previous settings. To set aside an override causing a blank screen, choose **Review bypass**. Check the connector and hashes before choosing **Bypass and rescan**. This leaves startup settings in place. To set aside several kept overrides together, use the [reviewed group bypass](TROUBLESHOOTING.md#bypass-a-live-override-and-rescan). Keep the backup path for [recovery from another session or a terminal](TROUBLESHOOTING.md#undo-a-temporary-override).

For an interactive terminal trial, preview first.

```bash
ew=/opt/edid-wizard/bin/edid-wizard
sudo "$ew" write "$port" "$HOME/candidate.bin" --grace 30 --dry-run
sha256sum "$HOME/original.bin" "$HOME/candidate.bin"
```

Compare the two binary file hashes with **Active SHA-256** and **Proposed SHA-256**. Check the connector, backup directory, timer and confirmation word. The preview hashes cover decoded EDID bytes, so the hashes of text files can differ.

**Check the existing override separately.** A staged override can differ from the EDID Linux reports. For `write` (including `--stage`) and `write-group`, the review digest also covers the exact bytes in each connector’s override slot, or requires it to stay empty. Check the **existing override** hash or `empty` for every connector. Stop if you do not recognize a staged override.

If a preview without administrator access says the override is unreadable, confirmation with that digest can proceed only if the slot is empty. To replace an existing override, repeat the dry run with `sudo` and the root-owned CLI, check the override hash and use the new review digest. Repeat the preview if the slot changes.

In an interactive terminal, reviewed persistence and recovery commands (`persist`, `persist-group`, `unpersist`, `unpersist-group`, `confirm`, `reset-all`, `rehearse-recovery`, `retry-service-reload`) show the full plan and ask you to confirm directly without copying long hex digests. `write`, `write --stage`, `write-group`, `reprobe`, `clear-override --rescan/--disconnected`, `persist-model`, and `unpersist-model` still require `--confirm` (or `--yes`). For scripts or strict pinning, `--review-sha256` and `--installation-id` remain available. A preview leaves the connector available to other processes; if anything changes, inspect a fresh preview.

```bash
sudo "$ew" write "$port" "$HOME/candidate.bin" --grace 30 --review-sha256 "$review" --confirm
```

Pass `--review-sha256 "$review" --confirm` (or `--confirm` in an interactive terminal to pin without pasting the digest on commands that prompt). Keep `--review-sha256` in scripts to pin strictly to the preview.

Record the backup path. Type `KEEP` and press Enter before the deadline only if the intended mode is active and the picture is stable. A timeout or rejected response triggers a restore attempt. Check the terminal for the result. Keeping this trial leaves a temporary override in effect.

If you want to write the override and request a scan separately, follow [Stage a temporary override](#stage-a-temporary-override).

The CLI defaults `write` to a `15 s` interactive trial (`KEEP`) unless `--no-trial` or `--stage` is specified, and refuses `--no-trial` on a sole active local display without an SSH or serial session (unless `--allow-single-display-unsupervised` is passed). Live trials arm an independent out-of-process dead-man watchdog (via `systemd-run` when available, or a detached session process) before writing bytes so rollback still runs even after a `SIGKILL`, OOM kill or compositor crash, check DRM `link_status` immediately after mode scan, quarantine candidates that fail link training (`--clear-quarantine` to re-test), and run desktop/compositor layout restoration, quiescent link-down reset and VT relight if needed. Temporary live overrides also arm a volatile `/run/udev/rules.d` disconnect and monitor-swap guard that clears the slot if the monitor is unplugged or swapped. Check the override status and use the recorded backup if needed.

```bash
sudo "$ew" override-status "$port"
sudo "$ew" backups --connector "$port" --backup-dir /var/lib/edid-wizard/backups
```

(`backups` checks `$HOME/.edid-wizard/backups` by default and lists `.bin` snapshots only; pass `--backup-dir /var/lib/edid-wizard/backups` for live override snapshots, and run `sudo "$ew" persist-status "$port"` to list persistent `.json` installation archives.)

**Before a permanent install**, keep the exported candidate and undo the temporary override. During a browser trial use **Undo now**. If you kept the temporary test, use its exact backup path with the [recovery command](TROUBLESHOOTING.md#undo-a-temporary-override). After recovery, check the picture and the original bytes. You may need to restore the previous mode separately in desktop settings.

```bash
cmp "$HOME/original.bin" "/sys/class/drm/$port/edid"
sudo "$ew" override-status "$port"
```

For a first installation, check that `cmp` reports no differences and the override says `none`. An active or staged debugfs override blocks all three installation methods, even if its bytes match. Use the exported candidate in the CLI, or read the connector again before editing in the browser. If live activation is unavailable, review the firmware path separately.

For a first installation, preview and installation stop if the boot command line or the current Linux setting selects an EDID firmware file for this port. A manual setting, a shared default or a mapping left active after removal can hide the display’s own data. Boot without the mapping, read the display again and compare it with the original you saved. A setting that applies only to a different port can stay in place.

An existing systemd or udev installation also checks for firmware settings on its port before replacement, activation and confirmation. If a setting appears, use `persist-status` to inspect the conflict. You can still remove the managed installation. Removal leaves the separate firmware setting in place.

### Stage a temporary override

Use this option only when you need to control when the app requests a mode scan. **Staging has no countdown.** Linux can use the new EDID immediately. Keep another way to reach the machine. Use the same `ew` and `port` as above. Omit both `--grace` and `--confirm-word` for staging.

```bash
sudo "$ew" write "$port" "$HOME/candidate.bin" --stage --dry-run
```

Check the connector, active and proposed EDID hashes, existing override and backup directory. Pass `--review-sha256 "$review" --confirm` (on `write --stage`, `--confirm` is required).

```bash
sudo "$ew" write "$port" "$HOME/candidate.bin" --stage --review-sha256 "$review" --confirm
sudo "$ew" override-status "$port"
```

Save the staging backup path and keep its `.override.json` beside it. To test the staged bytes, preview a scan in an interactive terminal. For a readable slot on a connected display, **Display sources → Preview a display scan or temporary override change in a terminal** shows the available preview commands.

```bash
sudo "$ew" reprobe "$port" --dry-run
```

Check that the override hash matches your candidate and review the current EDID. An empty slot requests only a mode scan. A nonempty slot starts a supervised trial. Pass `--review-sha256 "$review" --confirm` (on `reprobe`, `--confirm` is required; in an interactive terminal `--confirm` alone prompts without pasting `--review-sha256`).

```bash
sudo "$ew" reprobe "$port" --review-sha256 "$review" --confirm
```

Check the mode and picture before typing `KEEP` within 30 seconds. If the trial expires, undo attempts to restore the state just before the scan. The earlier staging write can still be in effect. Use the [staging backup](TROUBLESHOOTING.md#undo-a-temporary-override) to reverse that write.

### Scan several connected displays

Use one `reprobe` review for two to sixteen distinct connectors. This can blank all selected screens. Keep an independent console available and choose the connectors by name. Empty slots stay empty. Each staged override has a backup and participates in one timed trial.

```bash
other=card1-DP-1
sudo "$ew" reprobe "$port" "$other" --dry-run
```

Check every readback and slot, then keep the arguments in the same order and pass `--review-sha256 "$review" --confirm` (`--confirm` is required on `reprobe`).

```bash
sudo "$ew" reprobe "$port" "$other" --review-sha256 "$review" --confirm
```

If every slot is empty, the command reports the refreshed EDIDs without asking for `KEEP`. Otherwise, check every display before typing `KEEP` once. On cancellation or expiry, the trial attempts to restore the previous staged states. An empty slot keeps its refreshed EDID. A scan can reveal a display change, so check the final report before continuing.

## Test several displays together

Use a group trial when each display needs its own edit and you want one decision for all of them. When [Polkit desktop authentication](INSTALL.md#one-click-desktop-authentication-polkit) is configured, you can run group trials directly from your standard user web session (otherwise use an [administrator web session](INSTALL.md#optional-administrator-web-session)). Keep a working console or remote session outside the group. All selected screens can go blank.

1. In the same browser tab, read each connector, review its edit and choose **Apply changes** to update its browser copy. Export each candidate under a different name. Reloading or closing the tab clears its drafts.
2. Open **More → Saved copies**, select one eligible saved copy per connector and choose **Review selected displays**. The editor reads every selected display again. Check each connector’s changes and existing override. If an override is unreadable, the live test requires an empty slot. A changed slot or EDID stops the test. Review the displays again. Set the shared countdown, which defaults to 30 seconds.
3. Choose **Start group trial**. Check the active mode and picture on every display before choosing **Keep all**. Choose **Undo all**, press **F8** while this tab has focus or let the countdown expire to ask the server to restore every display in this trial. Leave the server running until it reports the result.

For a terminal trial, repeat `--display` with each connector, its saved original and its candidate. Substitute your own connectors and files below. Preview the pairs and hashes first.

```bash
ew=/opt/edid-wizard/bin/edid-wizard
port=card1-HDMI-A-1
other=card1-DP-1
"$ew" write-group \
  --display "$port" "$HOME/original.bin" "$HOME/candidate.bin" \
  --display "$other" "$HOME/other-original.bin" "$HOME/other-candidate.bin" \
  --grace 30 --dry-run
```

Check every pair, each [existing override](#test-on-a-display) and the shared trial options. If any slot is unreadable and you intend to replace its contents, repeat the whole preview with `sudo "$ew" write-group` and the same arguments. Pass `--review-sha256 "$review" --confirm` from the preview (`--confirm` is required on `write-group`).

```bash
sudo "$ew" write-group \
  --display "$port" "$HOME/original.bin" "$HOME/candidate.bin" \
  --display "$other" "$HOME/other-original.bin" "$HOME/other-candidate.bin" \
  --grace 30 --review-sha256 "$review" --confirm
```

Save the backup path for each connector. Type `KEEP` and press Enter only if every display shows a stable picture in its intended mode. A kept group remains temporary. [Restore the group](TROUBLESHOOTING.md#undo-a-group-trial) before staging a boot trial.

## Stage several displays for the next boot

Stage new systemd installations, replacements and removals together. Each display receiving a trial needs a working override endpoint, a fresh read of its active EDID and an edited candidate. Undo temporary overrides first. Finish any pending installation trial before replacing it. Keep a working console outside the group.

In **More → Saved copies**, review the selected displays and choose **Check next-boot trial**. Check the connector, hashes, changes, planned files and any installation ID being replaced for each display. For a new set, choose **Install next-boot trials**. For replacements, check **Replace the systemd installation** for each named connector and choose **Replace and install trials**. The current picture stays unchanged.

**To remove saved overrides in the same operation**, mark the systemd installations in **Installations**. In **More → Saved copies**, select the edits for the other displays and choose **Review edits and removals**. If you start without marks, choose **Combine with removals…**, select the saved systemd installations and choose **Review startup changes**. Check each connector and installation ID. Confirm each replacement and removal separately before choosing **Apply startup changes**.

A combined group covers 2 to 16 different connectors, with at least one trial and one removal. A removal can target an unplugged display. It takes effect when the group is saved, ends any pending trial for that connector and keeps the backup. It leaves the current picture alone. If another display's trial expires, that recovery does not reinstate a removed override.

For the CLI, review the same pairs in the same order. Reuse the variables from the [group trial](#test-several-displays-together). The example below stages two first installations.

**To replace an existing systemd installation**, check `sudo "$ew" persist-status "$port" --json` and match the 32-character installation ID to your saved record. Set `id` to that value and add `--replace "$port" "$id"` to **both** commands below. Repeat once for each replacement. Leave it out for new installations. The first file after each `--display` connector must match its current EDID, including a managed override if active. The app checks replacement limits against the original saved with that installation.

**To include a removal from the CLI**, set `retiring` and `retiring_id` from the saved installation's status. Add `--remove "$retiring" "$retiring_id"` to both commands. To keep one trial and remove the other installation, replace its entire `--display` line with this option in both commands. For removals alone, use `unpersist-group`.

```bash
sudo "$ew" persist-group \
  --display "$port" "$HOME/original.bin" "$HOME/candidate.bin" \
  --display "$other" "$HOME/other-original.bin" "$HOME/other-candidate.bin" \
  --dry-run
```

After checking every target, both hashes and any installation IDs being replaced or removed, confirm interactively in the terminal (or pass `--review-sha256 DIGEST --confirm` when scripting non-interactively). The group review covers the connectors, active EDIDs, edits, prior installations and boot trial policy. Repeat the review if anything changes.

```bash
sudo "$ew" persist-group \
  --display "$port" "$HOME/original.bin" "$HOME/candidate.bin" \
  --display "$other" "$HOME/other-original.bin" "$HOME/other-candidate.bin" \
  --review-sha256 "$review" --confirm
```

The installer stages the trials and removals together. If a step fails, it attempts to undo the entire set. If recovery is incomplete, [preserve the transaction record](TROUBLESHOOTING.md#undo-a-group-trial) and check every member before restarting.

Save **each installation ID and backup path** somewhere accessible with the screens blank. Connect every display receiving a trial before restarting. The recovery service can record the trial boot even if its display is unplugged.

On the trial boot, [verify every display](#verify-and-keep) and check the picture on each screen before keeping any installation. In the CLI, use each connector's printed verification command with its own candidate path and saved ID. Confirm each installation separately. On a later boot, recovery attempts to remove each unconfirmed first installation and restore the previous installation for each unconfirmed replacement. Confirmed installations stay in place.

## Configure a boot trial

To try a udev override immediately, follow [Try udev on this boot](#try-udev-on-this-boot). For a trial on the next boot, use the steps below.

When [Polkit desktop authentication](INSTALL.md#one-click-desktop-authentication-polkit) is configured, you can run **Review installation** directly from your standard user web session (startup changes always prompt for your password, falling back to terminal `sudo` instructions otherwise). Otherwise, use an [administrator web session](INSTALL.md#optional-administrator-web-session) and choose **Review installation**. Select a method and set **Recovery** to **Apply on next boot and ask me to confirm (recommended)**. Choose **Check installation**. Check the connector, resolved method, EDID SHA-256, **Planned files** and recovery plan (on Polkit-enabled dialogs, digests, 32-character IDs, and pending backup paths sit inside **Technical details**). Match any **Replaces installation** ID to your saved record.

For firmware, inspect **Boot targets**. Match each kernel to its main initrd (initramfs) and any early microcode images in load order. Check every **Rebuild** output path and its Linux release, including additional images for the same kernel. Stop if the selection differs from the entries you intend to boot.

Choose **Install on** followed by the connector name only after those checks. The editor submits the plan’s review digest and any previous installation ID. Save the new installation ID and backup path. If the app requests administrator access, [continue in the terminal](#continue-an-installation-in-the-terminal).

| Method | When the change can take effect |
| --- | --- |
| `firmware` | Early during a later boot, through the kernel command line and a verified initramfs image |
| `systemd` | A boot service requests a live override before the display manager |
| `udev` | A matching device event requests a live override through systemd when available or directly through the udev rule |
| `auto` | Checks the live override route and available services, then considers firmware. Read the resolved choice in the preview. |

Next-boot trial recovery (`--grace` on systemd hosts) is enabled by default for `persist`. When systemd is unavailable, implicit immediate `udev` writes are refused — pass `--oneshot` or `--no-grace` explicitly. Unconfirmed `--grace` installs arm a 5-minute (`300 s`, with a 60-second warning) Boot-1 confirmation deadline timer across all non-rehearsal grace methods (`systemd`, `udev`, and `firmware`). Permanent installation without recovery (`--no-grace`) requires a confirmed live trial of the same candidate on the current boot or explicit `--allow-untested` (and still blocks untested permanent installs on a sole local display without SSH/serial recovery unless `--allow-single-display-unsupervised` is passed). For firmware installations, EDID Wizard maintains a visible 10-second boot menu on GRUB, `systemd-boot` (including UKI systems), Limine, and rEFInd whenever the menu would otherwise be hidden or shorter than 10 seconds (longer timeouts and indefinite waits stay untouched; `rpm-ostree` clears `menu_auto_hide` without rewriting static GRUB timeout), pairs a recovery entry (or recovery `.efi` image on UKIs, or relies on native OSTree deployment rollback on `rpm-ostree` systems), and restores the display live on Boot 2 (or reboots once cleanly under kernel lockdown) if left unconfirmed. On SteamOS, or on a Secure Boot UKI system without local `sbctl` signing keys, use `--method systemd` or `--method udev`. The CLI alternative below pins the firmware method. Use one installation route per display. Use only a method that passes preflight on this machine.

When replacing a working systemd or udev installation, use the same method. The review identifies the installation being replaced. If its settings hide capabilities such as a higher refresh rate, **Review installation** can check the proposed change against the saved original. Direct testing still uses the current display limits. A preview leaves the display unchanged. When an old override masks the native EDID, the service temporarily clears the override. It sends the replacement only after verifying the exposed EDID against the saved original.

Before a replacement trial, the app checks whether it could restore the old settings. If they fail current display or driver checks, the app refuses the trial. Keep the backup from each installation at its recorded path. Recovery needs both the new archive and the previous one.

### Continue an installation in the terminal

If you started in the browser, open **Terminal instructions for an administrator**. Check the root-owned CLI path. Export **Binary (.bin)** with **Save an offline draft** unchecked. If only a draft is available, keep it offline. In the download directory, use the actual filename and run the suggested status check and dry run. If an install was already attempted, check its outcome before retrying.

Match **Proposed SHA-256** to the browser’s EDID hash. Check that the connector, method, recovery settings and previous installation ID agree. Stop if a first installation would replace anything. In that same command, replace `--dry-run` with `--review-sha256 DIGEST --confirm`. Use the digest from the **terminal dry run** for `DIGEST`. The EDID hash alone identifies only the file contents. For a replacement, also add `--previous-installation-id ID` with the verified ID.

### Preview a firmware trial in the terminal

Set `ew` and `port` as in the [display test](#test-on-a-display) and preview your saved binary.

```bash
sudo "$ew" persist "$port" "$HOME/candidate.bin" --method firmware --grace --dry-run
```

Check the connector, both EDID hashes, planned paths, bootloader, image builder and recovery plan. Verify the [boot targets](#configure-a-boot-trial), including each kernel, early microcode image, initrd and **Rebuild** path with its Linux release. Copy the value after `--review-sha256` from this installation preview. The digest covers the selected boot targets and resolved method, even with `--method auto`. If a kernel update or boot selection changes the plan, preview again. In an interactive terminal you may omit the review digest and confirm after checking the summary. For scripted runs, choose **one** of the following commands.

```bash
sudo "$ew" persist "$port" "$HOME/candidate.bin" --method firmware --grace \
  --review-sha256 "$review" --confirm
```

To replace an existing installation, set `previous` to the verified 32-character ID shown by the preview and include `--previous-installation-id`:

```bash
sudo "$ew" persist "$port" "$HOME/candidate.bin" --method firmware --grace \
  --previous-installation-id "$previous" --review-sha256 "$review" --confirm
```

Store the **32-character installation ID**, backup path and removal instructions somewhere accessible if the display goes blank. Save other work and reboot normally. The first subsequent boot on which the recovery service runs is the test boot. If you leave the trial unconfirmed, the service attempts recovery on a later distinct boot. Firmware already loaded can remain active until another reboot. If recovery fails or the service never runs, follow [manual recovery](TROUBLESHOOTING.md#blank-screen-after-installation).

### Try udev on this boot

Use this option for a first installation on the connector. It applies the EDID immediately, with no countdown. Keep another screen or console available.

When [Polkit desktop authentication](INSTALL.md#one-click-desktop-authentication-polkit) is configured, you can run one-shot `udev` trials from your standard user web session (otherwise use an [administrator web session](INSTALL.md#optional-administrator-web-session)). Choose **Review installation → Recovery → One-shot udev trial now (immediate, no countdown)**. Choose **Check installation**, review the connector and file details, then choose **Install on** followed by the connector name.

For the terminal option, set `ew` and `port` as in the [display test](#test-on-a-display) and preview the saved binary.

```bash
sudo "$ew" persist "$port" "$HOME/candidate.bin" --method udev --oneshot --dry-run
```

Check the connector, EDID hashes and planned files, then pass `--review-sha256 "$review" --oneshot --confirm` (or confirm interactively in a terminal). On `persist`, **`--oneshot`** starts the trial immediately. Leave out `--grace`.

```bash
sudo "$ew" persist "$port" "$HOME/candidate.bin" --method udev \
  --review-sha256 "$review" --oneshot --confirm
```

Save the installation ID and backup path. [Verify the EDID and picture](#verify-and-keep) on this same boot.

## Verify and keep

During the trial boot, check the active resolution and refresh rate in desktop settings. If the desktop selected a fallback, switch to the intended mode and check that the picture stays stable. Leave the trial unconfirmed if the mode is missing or unstable.

In **Quick fix**, open **Installations** in the status bar (if status is access-limited on a standard-user Polkit session, choose **Verify with Polkit** — read-only status checks do not auto-prompt), choose the saved installation and select **Refresh status**. Match its ID (under **Technical details** on Polkit-enabled dialogs) to your saved record and check for **Active · awaiting your confirmation** on a pending trial boot (or **Installed bytes verified** once confirmed). Or open a new Bash terminal and set the variables again. The printed verification command uses the absolute path of your candidate, so keep that file in place.

```bash
ew=/opt/edid-wizard/bin/edid-wizard
port=card1-HDMI-A-1
sudo "$ew" persist-status "$port"
sudo "$ew" verify "$port" "$HOME/candidate.bin" --installation-id "$id"
sudo "$ew" backups --connector "$port" --backup-dir /var/lib/edid-wizard/backups
```

You can also rehearse automatic next-boot recovery without installing EDID bytes:

```bash
sudo "$ew" rehearse-recovery "$port" --dry-run
```

`verify` compares the expected file with the installed and active EDID byte for byte, checks the recorded installation and reports outstanding issues (pass `--installation-id ID` when scripting against a specific record). A successful check cannot judge the visible picture.

**For this boot only**, stop after `verify` on a one-shot udev trial. Reboot without choosing **Keep installation** or running `confirm`. The trial cannot apply again. [Remove the saved installation](#remove-an-installation) before starting another trial.

**To keep the installation**, wait until `verify` succeeds and the picture is stable. Choose **Keep installation** and then **Picture works, keep it**, or run the separate `confirm` command below. For a one-shot trial, confirming before reboot keeps the udev rule across reboots and lets it apply again on later display events.

```bash
sudo "$ew" confirm "$port" --installation-id "$id" --confirm
```

At the next normal boot after confirmation, repeat the EDID and active mode checks to make sure the change survived.

**To update a confirmed one-shot**, [preview a regular udev replacement](INSTALL.md#updating-an-existing-udev-rule) without `--oneshot`. Match the previous installation ID and keep the method, file and recovery options unchanged when confirming the preview. An unconfirmed one-shot must be kept on its installation boot or removed before replacement.

An ordinary udev installation responds to events on the selected connector and to relevant hotplug events on its card. Property changes are ignored. For a numbered hotplug, the ID must belong to this connector. If the kernel omits the connector ID in sysfs, the rule checks the ID and connector name together in the card’s DRM state. If neither source is available, that numbered event cannot start the helper. When the helper observes a definite disconnect it can clear a temporary override that belongs to the installation. It verifies the exposed original before applying it again. A fast cable swap can hide the disconnect. If you change displays on the same port, remove the old installation and clear the old active override first, then read and identify the new display. Verify both status and active bytes after the event completes.

## Remove an installation

**Removal ends any pending trial and leaves no earlier installation in place.** If you want the previous settings back after a replacement trial, leave it unconfirmed for [automatic recovery](TROUBLESHOOTING.md#blank-screen-after-installation). Explicit removal keeps backups but does not undo an already loaded override.

In **Installations**, choose a saved record and **Mark for removal**. The mark stays in this tab and keeps the draft intact. **Undo removal mark** makes the draft available for testing or installation again. No startup files change until confirmation. Replacing the marked installation invalidates the selection.

To remove one marked installation, choose **More → Saved copies → Review marked removals**. For direct removal, select the record in **Installations** and choose **Remove installation**. Check the connector and installation ID, then choose **Remove installation** in the confirmation dialog. You can mark a firmware or udev installation individually. Only systemd installations can be grouped.

For CLI removal, preview the current installation by its full connector name, then confirm interactively (pass `--installation-id ID --confirm` when scripting).

```bash
sudo "$ew" unpersist "$port" --installation-id "$id" --dry-run
sudo "$ew" unpersist "$port" --installation-id "$id" --confirm
```

Reboot normally to clear already loaded state. Check `persist-status` and compare a fresh read with the original. Keep the backups until the expected display is working.

## Remove several systemd installations

In **Installations**, check 2 to 16 saved systemd installations. These are the same marks shown in **More → Saved copies**. Choose **Review removal** or **More → Saved copies → Review marked removals**. Check every connector and installation ID, including any unplugged displays. **Cancel** preserves the marks. **Clear selection** removes them from the tab. **Remove selected installations** ends any pending trials in the selection and removes their startup settings. It preserves the backups and leaves the current picture alone.

For CLI removal, list the saved installations, including unplugged displays. You can remove a trial without verifying the active picture or keeping the installation.

```bash
ew=/opt/edid-wizard/bin/edid-wizard
sudo "$ew" persist-status --json
```

Under `connectors`, match each `connector` and `installation_id` to your saved records. Check that each `installed_method` is `systemd`. If a [group operation is pending](TROUBLESHOOTING.md#undo-a-group-trial), resolve it before continuing.

```bash
read -r -p "First connector " port
read -r -p "First installation ID " id
read -r -p "Second connector " other
read -r -p "Second installation ID " other_id
sudo "$ew" unpersist-group \
  --installation "$port" "$id" \
  --installation "$other" "$other_id" --dry-run
```

In an interactive terminal, `unpersist-group` can confirm without `--review-sha256`. In scripts or non-interactive runs, copy the digest from this preview and pin it with `--review-sha256`. Repeat the preview if you change the order or any installation changes.

```bash
read -r -p "Removal review SHA-256 " review
sudo "$ew" unpersist-group \
  --installation "$port" "$id" \
  --installation "$other" "$other_id" --review-sha256 "$review" --confirm
```

Reboot and compare a fresh read on each connected display with its original. Removal does not reinstate an earlier installation. If removal fails, the app tries to restore the entire set. If it reports incomplete recovery, [keep the transaction record](TROUBLESHOOTING.md#undo-a-group-trial) and check every service before restarting.

## Remove all saved installations

Use `reset-all` only when you want to remove **every** EDID Wizard installation on this Linux system, including disconnected displays and disabled services. It covers firmware, systemd, regular udev rules, one-shots, boot trials and recovery rehearsals. Removal ends pending trials without restoring an earlier installation. It keeps backup archives and leaves live EDIDs and temporary overrides alone.

```bash
ew=/opt/edid-wizard/bin/edid-wizard
sudo "$ew" reset-all --dry-run
```

If the preview reports nothing to remove, stop here. Otherwise check each connector, label, method, trial state and backup path. For firmware, check the mapping, kernels and boot images that will be rebuilt. A blocked entry prevents approval. If you only want some entries, use [individual removal](#remove-an-installation) or [selected systemd removal](#remove-several-systemd-installations). Otherwise run `reset-all` interactively and confirm after reviewing the summary (or pass `--review-sha256 DIGEST --confirm` from the preview when scripting). If the inventory, files, archives, service settings or boot targets change, review again.

```bash
sudo "$ew" reset-all --review-sha256 "$review" --confirm
```

Each installation has a separate removal transaction. A later failure leaves successful removals in place. Check every result and [resolve any incomplete reset](TROUBLESHOOTING.md#reset-all-is-blocked-or-incomplete) before restarting. Add `--json` to either command for a structured report. After a successful reset, reboot and compare fresh reads with your saved originals.
