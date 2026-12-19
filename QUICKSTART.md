# Quick start

[Install EDID Wizard](INSTALL.md) first. You can inspect, edit and export files without administrator privileges. If you only want to learn the editor, open `fixtures/lg-g4-oled.bin` and stop after exporting. Use your own display’s EDID for every hardware operation.

## Save the original

In the browser, select a connector and choose **Read display**. In the status bar, choose **Save original** and **Download original**. The file `edid-original.bin` contains the original EDID bytes with no browser edits. Keep it private because it may contain a serial number. If you started from a file, this saves its decoded EDID as a binary. Use the downloaded path in place of `$HOME/original.bin` below.

For a terminal read, start with the following commands in Bash.

```bash
edid-wizard list
edid-wizard status
```

`list` includes DRM connectors that lack a readable EDID. `status` skips unreadable or structurally damaged data. For a missing row, check the connection or [save a diagnostic copy](TROUBLESHOOTING.md#save-a-display-that-fails-validation).

In `status`, the HDMI column identifies the declared vendor block (VSDB) and any HDMI Forum block (HF-VSDB or HF-SCDB). These labels do not establish the negotiated HDMI version. FRL and DSC describe the HDMI Forum data. The VRR column labels the source of each reported interval. **DP range** is the range Linux can use for DisplayPort refresh control when the driver and display support it. A question mark means the data could not be resolved. Use `inspect` to see the details.

Select the full connector name from the list. Replace `card1-HDMI-A-1` below throughout this guide. Keep a separate original for each physical display.

```bash
port=card1-HDMI-A-1
edid-wizard persist-status "$port"
edid-wizard read "$port" -o "$HOME/original.bin" --confirm
edid-wizard inspect "$HOME/original.bin"
```

**Read returns the EDID Linux currently exposes.** An existing override can already be in effect. Resolve any existing installation or temporary override before treating this file as the factory data. If status reports restricted access, check again with the [administrator CLI](INSTALL.md#administrator-installation). Outputs require new paths.

If the display reports data that fails validation, investigate the original before testing changes.

## Make a change

Run `edid-wizard gui`. In **Quick fix**, choose the same connector and **Read display**. Select **Limit refresh rate**, **Adjust variable refresh**, **Add a resolution**, **Limit color depth** or **Adjust HDR**. Pick settings within the display’s advertised limits.

For **Add a resolution**, choose the physical block in **Timing list**. Under **Placement**, append, insert or replace the intended entry. Enter the width, height and refresh rate, then pick the method under **Calculation**. Check how much room the list has before adding a mode.

1. Choose **Review changes** and inspect the modes, warnings and changed bytes. Check the encoded refresh rate or brightness as well as the value you entered.
2. Choose **Apply changes** to update the browser copy. **Reset browser copy** returns to the original read. **History** keeps up to ten changes in this tab until reload or close.
3. Open **Export, test or install → Export file**. Select **Binary (.bin)**, check the comparison and choose **Download**. Save `edid-modified.bin` as `$HOME/candidate.bin` or use its actual path below. Keep the original separate. If only an offline draft is available, stop here.

In **Expert → All modes**, locate the detailed timing and note its block.

- For the base block or first readable CTA extension, open **Fields → Detailed Timings**. For the first readable DisplayID section, use **Fields → DisplayID Timings**. Expand the matching entry, edit **Clock (kHz)** and choose **Preview**.
- For a VTB block or a later CTA or DisplayID section, open **Resolutions** and select the **Resolution block**. Choose **Edit** on the timing. Set **Calculation** to **Manual** and **Calculate from** to **Pixel clock (kHz)**. Enter the clock and choose **Review changes**.

Check the resulting rate and changed bytes, then choose **Apply changes** and **Export**. For records that refer to other modes, choose **Reset list** and review the linked modes together. [Editing and standards](STANDARDS.md) includes working file examples, byte limits and ordered CLI plans.

An offline file can be edited and exported. Testing or installing from the browser requires a current connector read. If a port is unplugged or its status is unknown, the editor cannot use cached bytes as a current read. Changing the selector invalidates the previous target. Read it again before making device changes.

## Check the saved bytes

```bash
edid-wizard diff "$HOME/original.bin" "$HOME/candidate.bin"
edid-wizard validate "$HOME/candidate.bin" --original "$HOME/original.bin"
edid-wizard validate "$HOME/candidate.bin" --connector "$port"
```

Resolve file errors and unexpected differences before continuing. An offline draft is for design work only. If `validate --connector` fails, do not start a live trial.

**Replacing a systemd or udev installation?** The connector check uses the EDID Linux reports now. An active override can hide a capability you want to restore. If that explains the failure, check the installation ID and use the [boot trial preview](#configure-a-boot-trial) with the same method or a [systemd group preview](#stage-several-displays-for-the-next-boot) with `--replace`. The preview can verify a replacement against the saved original. Stop if it fails.

## Test on a display

Have a second working output, console or remote session available. A valid timing can still produce a blank picture. Allow for a reboot if undo fails. On the [Linux 6.1 Bochs test display](TROUBLESHOOTING.md#undo-a-temporary-override), clearing the override did not reliably restore the original EDID until reboot. The examples below use a [root-owned installation](INSTALL.md#administrator-installation) at `/opt/edid-wizard`. Substitute your administrator’s executable path if it differs.

**Check the active mode.** Linux can report the edited EDID while the desktop still uses the old mode. Open display settings before starting and allow enough time to test the change. During the trial, select the intended resolution and refresh rate on the correct output. Check that both stay active and the picture stays stable. For a refresh cap, check that the modes you meant to remove are gone.

In an [administrator web session](INSTALL.md#optional-administrator-web-session), read the connector, review your edit again and apply it to the browser copy.

1. Choose **Test on display**. Check the connector and EDID SHA-256 against the reviewed edit. Set the timer to 1–120 seconds. It defaults to 15.
2. Choose **Start trial** to apply the temporary override. Record the backup path. Closing the dialog leaves the timer running.
3. Choose **Keep** only after testing the change. If the mode is missing or you cannot finish the check, choose **Undo now**. Let the timer expire if the screen goes blank. Keep the server running until it reports the outcome.

For an interactive terminal trial, preview first.

```bash
ew=/opt/edid-wizard/bin/edid-wizard
sudo "$ew" write "$port" "$HOME/candidate.bin" --grace 30 --dry-run
```

If the target and changes are correct, start the trial.

```bash
sudo "$ew" write "$port" "$HOME/candidate.bin" --grace 30 --confirm
```

Record the backup path. Type `KEEP` and press Enter before the deadline only if the intended mode is active and the picture is stable. A timeout or rejected response triggers a restore attempt. Check the terminal for the result. Keeping this trial leaves a temporary override in effect.

The CLI also attempts to restore an unconfirmed trial when interrupted with Ctrl+C or when it receives a normal termination or terminal hangup signal. Stopping the local web server this way closes pending trials. A forced kill or power loss can prevent cleanup. Check the override status and use the recorded backup if needed.

```bash
sudo "$ew" override-status "$port"
```

**Before a permanent install**, keep the exported candidate and undo the temporary override. During a browser trial use **Undo now**. If you kept the temporary test, use its exact backup path with the [recovery command](TROUBLESHOOTING.md#undo-a-temporary-override). After recovery, check the picture and the original bytes. You may need to restore the previous mode separately in desktop settings.

```bash
cmp "$HOME/original.bin" "/sys/class/drm/$port/edid"
sudo "$ew" override-status "$port"
```

For a first installation, check that `cmp` reports no differences and the override says `none`. An active or staged debugfs override blocks all three installation methods, even if its bytes match. Use the exported candidate in the CLI, or read the connector again before editing in the browser. If live activation is unavailable, review the firmware path separately.

For a first installation, preview and installation stop if the boot command line or the current Linux setting selects an EDID firmware file for this port. A manual setting, a shared default or a mapping left active after removal can hide the display’s own data. Boot without the mapping, read the display again and compare it with the original you saved. A setting that applies only to a different port can stay in place.

## Test several displays together

Use a group trial when each display needs its own edit and you want one decision for all of them. The browser trial requires an [administrator web session](INSTALL.md#optional-administrator-web-session). Keep a working console or remote session outside the group. All selected screens can go blank.

1. In the same browser tab, read each connector, review its edit and choose **Apply changes** to update its browser copy. Export each candidate under a different name. Reloading or closing the tab clears its drafts.
2. Open **Expert → Drafts**, select one eligible draft per connector and choose **Review selected displays**. The editor reads every display again. Check each connector’s changes and set the shared countdown, which defaults to 30 seconds.
3. Choose **Start group trial**. Check the active mode and picture on every display before choosing **Keep all**. **Undo all** or a timeout asks the server to restore the previous state of every display. Leave the server running until it reports the result.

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

If every pair is correct, start the timed trial from an interactive terminal.

```bash
sudo "$ew" write-group \
  --display "$port" "$HOME/original.bin" "$HOME/candidate.bin" \
  --display "$other" "$HOME/other-original.bin" "$HOME/other-candidate.bin" \
  --grace 30 --confirm
```

Save the backup path for each connector. Type `KEEP` and press Enter only if every display shows a stable picture in its intended mode. A kept group remains temporary. [Restore the group](TROUBLESHOOTING.md#undo-a-group-trial) before staging a boot trial.

## Stage several displays for the next boot

Stage new systemd installations, replacements and removals together. Each display receiving a trial needs a working override endpoint, a fresh read of its active EDID and an edited candidate. Undo temporary overrides first. Finish any pending installation trial before replacing it. Keep a working console outside the group.

In **Expert → Drafts**, review the selected displays and choose **Check next-boot trial**. Check the connector, hashes, changes, planned files and any installation ID being replaced for each display. For a new set, choose **Install next-boot trials**. For replacements, check **Replace the systemd installation** for each named connector and choose **Replace and install trials**. The current picture stays unchanged.

**To remove saved overrides in the same operation**, select the drafts you want to install or replace and choose **Combine with removals…**. Select the saved systemd installations to remove, then choose **Review startup changes**. Check each connector and installation ID. Confirm each replacement and removal separately before choosing **Apply startup changes**.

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

After checking every target, both hashes and any installation IDs being replaced, copy the 64-character value shown after `--review-sha256`. The group review covers the connectors, active EDIDs, edits, prior installations and boot trial policy. Repeat the review if anything changes.

```bash
read -r -p "Group review SHA-256 " review
sudo "$ew" persist-group \
  --display "$port" "$HOME/original.bin" "$HOME/candidate.bin" \
  --display "$other" "$HOME/other-original.bin" "$HOME/other-candidate.bin" \
  --review-sha256 "$review" --confirm
```

The installer stages the trials and removals together. If a step fails, it attempts to undo the entire set. If recovery is incomplete, [preserve the transaction record](TROUBLESHOOTING.md#undo-a-group-trial) and check every member before restarting.

Save **each installation ID and backup path** somewhere accessible with the screens blank. Connect every display receiving a trial before restarting. The recovery service can record the trial boot even if its display is unplugged.

On the trial boot, [verify every display](#verify-and-keep) and check the picture on each screen before keeping any installation. In the CLI, use each connector's printed verification command with its own candidate path and saved ID. Confirm each installation separately. On a later boot, recovery attempts to remove each unconfirmed first installation and restore the previous installation for each unconfirmed replacement. Confirmed installations stay in place.

## Configure a boot trial

In an [administrator web session](INSTALL.md#optional-administrator-web-session), choose **Review installation**. Select a method and set **Recovery** to **Trial on the next boot**. Choose **Check installation** to preview the resolved method and files. Check the target, EDID SHA-256 and recovery plan before choosing **Install on** followed by the connector name. Save the installation ID and backup path. If the app requests administrator access, use the exported candidate and the root-owned CLI instead.

| Method | When the change can take effect |
| --- | --- |
| `firmware` | Early during a later boot, through the kernel command line and a verified initramfs image |
| `systemd` | A boot service requests a live override before the display manager |
| `udev` | A matching device event requests a live override through systemd when available or directly through the udev rule |
| `auto` | Checks the live override route and available services, then considers firmware. Read the resolved choice in the preview. |

A next-boot trial uses `persist --grace` **without a duration**. It requires systemd. The CLI alternative below pins the firmware method. Use one installation route per display. Use only a method that passes preflight on this machine.

When replacing a working systemd or udev installation, use the same method. The review identifies the installation being replaced. If its settings hide capabilities such as a higher refresh rate, **Review installation** can check the proposed change against the saved original. Direct testing still uses the current display limits. A preview leaves the display unchanged. When an old override masks the native EDID, the service temporarily clears the override. It sends the replacement only after verifying the exposed EDID against the saved original.

Before a replacement trial, the app checks whether it could restore the old settings. If they fail current display or driver checks, the app refuses the trial.

```bash
sudo "$ew" persist "$port" "$HOME/candidate.bin" --method firmware --grace --dry-run
```

Verify the exact connector, file hashes, bootloader, image builder and recovery plan. For a **first installation**, use the command below. It stops if another installation has appeared on this connector.

```bash
sudo "$ew" persist "$port" "$HOME/candidate.bin" --method firmware --grace --confirm
```

For a **replacement**, keep the method shown in the preview and add `--previous-installation-id` followed by the 32-character ID from **Replaces installation** to the confirmed command. If that installation changed or disappeared, repeat the dry run and check the result before continuing.

Store the **32-character installation ID**, backup path and removal instructions somewhere accessible if the display goes blank. Save other work and reboot normally. The first subsequent boot on which the recovery service runs is the test boot. If you leave the trial unconfirmed, the service attempts recovery on a later distinct boot. Firmware already loaded can remain active until another reboot. If recovery fails or the service never runs, follow [manual recovery](TROUBLESHOOTING.md#blank-screen-after-installation).

## Verify and keep

During the trial boot, check the active resolution and refresh rate in desktop settings. If the desktop selected a fallback, switch to the intended mode and check that the picture stays stable. Leave the trial unconfirmed if the mode is missing or unstable.

In **Quick fix**, open **Check or undo an installation**, choose the saved installation and select **Refresh status**. Match its ID to your saved record and check for **Installed bytes verified**. Or open a new Bash terminal and set the variables again. The printed verification command uses the absolute path of your candidate, so keep that file in place.

```bash
ew=/opt/edid-wizard/bin/edid-wizard
port=card1-HDMI-A-1
sudo "$ew" persist-status "$port"
read -r -p "Installation ID saved at install time: " id
sudo "$ew" verify "$port" "$HOME/candidate.bin" --installation-id "$id"
```

`verify` compares the expected file with the installed and active EDID byte for byte, checks the saved installation ID and reports outstanding issues. A successful check cannot judge the visible picture. Only after both checks pass during the trial boot, choose **Keep installation** and confirm with **Picture works, keep it**, or run the following.

```bash
sudo "$ew" confirm "$port" --installation-id "$id" --confirm
```

At the next normal boot after confirmation, repeat the EDID and active mode checks to make sure the change survived.

An ordinary udev installation responds to events on the selected connector and to relevant hotplug events on its card. Property changes are ignored. For a numbered hotplug, the ID must belong to this connector. If the kernel omits the connector ID in sysfs, the rule checks the ID and connector name together in the card’s DRM state. If neither source is available, that numbered event cannot start the helper. When the helper observes a definite disconnect it can clear a temporary override that belongs to the installation. It verifies the exposed original before applying it again. A fast cable swap can hide the disconnect. If you change displays on the same port, remove the old installation and clear the old active override first, then read and identify the new display. Verify both status and active bytes after the event completes.

For immediate application through udev, `persist --method udev --oneshot` is a different trial. It has no countdown. Verify and confirm during the **installation boot**. Without confirmation the consumed trial will not apply again after reboot. Use **Remove installation** to retire the saved configuration. The flags `--oneshot` and `--grace` are mutually exclusive.

## Remove an installation

**Removal ends any pending trial and leaves no earlier installation in place.** If you want the previous settings back after a replacement trial, leave it unconfirmed for [automatic recovery](TROUBLESHOOTING.md#blank-screen-after-installation). Explicit removal keeps backups but does not undo an already loaded override.

In **Check or undo an installation**, select the record and choose **Remove installation**. Verify the connector and installation ID before choosing **Remove installation** again. For CLI removal, preview the current installation by its full connector name and ID.

```bash
sudo "$ew" unpersist "$port" --installation-id "$id" --dry-run
sudo "$ew" unpersist "$port" --installation-id "$id" --confirm
```

Reboot normally to clear already loaded state. Check `persist-status` and compare a fresh read with the original. Keep the backups until the expected display is working.

## Remove several systemd installations

In **Check or undo an installation**, select 2 to 16 saved systemd installations and choose **Review removal**. Check every connector and installation ID, including any unplugged displays. Cancel to change the selection. **Remove selected installations** ends any pending trials in the selection and removes their startup settings. It preserves the backups and leaves the current picture alone.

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

Check both entries and copy the review digest from this preview. Repeat the preview if you change the order or any installation changes.

```bash
read -r -p "Removal review SHA-256 " review
sudo "$ew" unpersist-group \
  --installation "$port" "$id" \
  --installation "$other" "$other_id" --review-sha256 "$review" --confirm
```

Reboot and compare a fresh read on each connected display with its original. Removal does not reinstate an earlier installation. If removal fails, the app tries to restore the entire set. If it reports incomplete recovery, [keep the transaction record](TROUBLESHOOTING.md#undo-a-group-trial) and check every service before restarting.
