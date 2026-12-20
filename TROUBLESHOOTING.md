# Troubleshooting and recovery

## Blank screen after installation

1. If a temporary countdown is running, let it expire. Leave the terminal or local server running so it can attempt recovery. Do not confirm a blank or unstable picture.
2. Reach the installed system from a working display, text console or existing remote session. For firmware, use the boot menu’s **Recovery without EDID** or **Recovery … (no EDID override)** entry when available. The recovery entry omits the EDID mapping. The saved installation still exists.
3. For a `persist --grace` trial, the first boot after installation that reaches the recovery service records the test boot. If the trial remains unconfirmed on a later boot, the service tries to restore the previous installation or remove the trial if none existed. If the saved EDID fails current checks, the trial can remain installed. If recovery fails or the service never runs, use step 4. Firmware already loaded can remain active until another reboot.
4. Check the current record before removal. Run these commands from the affected installation, substituting its full connector name and root-owned executable. Verify the installation ID against the one saved at install time.

```bash
ew=/opt/edid-wizard/bin/edid-wizard
port=card1-HDMI-A-1
sudo "$ew" persist-status "$port" --json
read -r -p "Installation ID to remove: " id
sudo "$ew" unpersist "$port" --installation-id "$id" --dry-run
```

If this identifies the intended record, remove it and reboot normally. Running `unpersist` removes the current installation without reinstating an earlier one.

```bash
sudo "$ew" unpersist "$port" --installation-id "$id" --confirm
```

A live USB has its own system directories, loader and state. Running `unpersist` against that environment will not repair the installed system. If the installed system cannot start, use its distribution’s rescue procedure and preserve its original files, boot menu and recovery evidence.

## Undo a temporary override

Use a Bash terminal and the exact `.bin` path from the display trial, `write`, `write-group` or `clear-override`. Leave the matching `.override.json` beside it. The pair records both the original DRM property and the previous override, which may have been absent.

```bash
ew=/opt/edid-wizard/bin/edid-wizard
port=card1-HDMI-A-1
sudo "$ew" override-status "$port"
```

The override slot and the DRM property are separate. `Override SHA-256: none` means the slot is empty. `DRM property SHA-256: unavailable` means the app has no current EDID. A disconnected port or one with unknown status can still have cached bytes. If the same report shows `connected=True`, Linux returned an empty EDID. The override is then reported as inactive even if the slot still contains bytes.

If `clear-override` saved a prior override, first check that the same display is connected and the DRM property has a SHA-256 digest. If the property is unavailable, reconnect and check again before attempting the restore.

```bash
read -r -p "Full backup .bin path: " snapshot
sudo "$ew" restore-override "$snapshot" --dry-run
```

Confirm the connector, the active EDID and the staged override. Check what the backup will restore. A previous override can differ from the original EDID, and an empty previous slot calls for clearing the trial override. If the display, slot or backup pair has changed unexpectedly, stop and inspect the current state. In the browser, **Trial history → Check current state** compares each connector with the trial you selected.

To proceed, paste the review digest from this preview. A changed plan requires a fresh preview. If the operation calls for `--activate`, include it in both commands.

```bash
read -r -p "Recovery review SHA-256 " review
sudo "$ew" restore-override "$snapshot" --review-sha256 "$review" --confirm
sudo "$ew" override-status "$port"
```

If there was no previous override, undo clears the trial override and leaves the driver to supply the EDID. If the native EDID has already returned, no mode scan is needed.

**Linux 6.1 with Bochs.** On this virtual display, the connector could still report `connected` with an empty EDID after the override was cleared. Even after a mode scan, the original EDID did not reliably return until reboot. If that happens, keep the snapshot pair, check for startup overrides and reboot from a working console or remote session. Verify the original bytes, active mode and picture before testing again.

For a live-write snapshot that still owns the override, restoring a previously active override checks the saved bytes against the current display and driver limits. A retry requests a fresh scan even if the EDID already matches. It skips rewriting identical override bytes.

A snapshot from `clear-override` works differently. The connector must expose a readable EDID first. `restore-override` puts the saved override back in the slot and verifies the slot only. It does not request a scan and refuses `--activate`. Check the active EDID and the picture separately.

If the snapshot came from a staged write, reconnect if instructed, or use `restore-override` with `--activate` when the driver supports reprobe. Restoration can refuse a changed device or an unrelated override. Check the connector before retrying.

Before installing a tested change, keep the exported candidate and run `cmp "$HOME/original.bin" "/sys/class/drm/$port/edid"` against the original you saved before testing. Before a new systemd or udev installation, check that `override-status` shows no override. An existing debugfs override also takes precedence over firmware, even when the bytes match. If one is visible, undo it and read the display again. If a previous installation is already active, use its recorded method and check the replacement ID during review.

If restoration fails, keep the backup pair offline and check `override-status`. If it shows no override, reconnect and read the display again. You may still be able to clear an old override that the app can no longer reapply. Only clear an override you recognize and intend to discard.

To discard a temporary override deliberately, first check that the same display is connected and the DRM property is readable. If it is unavailable, reconnect and check again. Once readable, `sudo "$ew" clear-override "$port" --confirm` saves another snapshot and clears the debugfs override. Reconnect to refresh the active property. A configured boot service or firmware override can still load again. Remove the installation separately if needed.

For a plain EDID backup, `edid-wizard restore backup.bin -o recovered.bin --confirm` writes a new file. It makes no device or boot changes. Persistence backups are installation records, distinct from both a plain EDID and a live snapshot.

## Undo a group trial

**If a group installation or removal appears interrupted**, wait for any running operation to finish. Then run `sudo "$ew" persist-status --json` with `ew` set to your [administrator CLI](INSTALL.md#administrator-installation). Under `connectors`, check `transaction_pending` and `issues` to identify the affected members. The same `group_recovery_path` can also appear on unrelated connectors.

If the group record remains, keep `transaction-group.json` private and in place. It blocks new group operations and prevents startup application, removal, confirmation and automatic recovery for affected members. If another process changed a file, recovery preserves that change and can leave its service disabled. Save the reported service and backup paths. Before rebooting, have an administrator compare the recorded files and service settings with the actual files and enabled units for each member. Do not delete the record to unblock the ports.

**Next-boot installations** have separate installation IDs. Open **Quick fix → Check or undo an installation** or check `persist-status` for every connector. Match each ID and backup path before using its removal command. Removing one installation leaves the others in place. For a set of managed systemd installations, [review all selected removals together](QUICKSTART.md#remove-several-systemd-installations), even with displays unplugged.

**Temporary group trials** use the override snapshots.

During the countdown choose **Undo all**, or let the timer expire. Keep the terminal or browser server running. If you closed the dialog, open **Display trial active** or **Trial history** in the same session. Reloading clears tab drafts, but the server still owns the timer.

If you kept a group or recovery failed, check **each connector**. The browser lists the backup and recovery command under its connector. The terminal prints each pair during the trial and identifies failed restores in the error. Some displays may already have recovered.

1. Match the connector to its exact snapshot from this trial. Use the [temporary override procedure](#undo-a-temporary-override) once per display that still needs restoration. Substitute its connector for `port` and its own backup for `snapshot`.
2. Compare the restored property with `sudo cmp "$snapshot" "/sys/class/drm/$port/edid"`. The snapshot belongs to the administrator. Check the picture and `sudo "$ew" override-status "$port"`. A pre-existing staged override can legitimately differ from the active property.
3. If the display changed or another writer replaced its override, preserve the backup pair and inspect the current connection. Do not copy another screen’s EDID or clear an unrelated override to force recovery.

## The change is missing after reboot

```bash
sudo "$ew" persist-status "$port" --json
sudo "$ew" verify "$port" "$HOME/candidate.bin" --installation-id "$id" --json
cmp "$HOME/candidate.bin" "/sys/class/drm/$port/edid"
```

Use the variables and expected binary from the [verification procedure](QUICKSTART.md#verify-and-keep). `cmp` is an additional byte comparison for a binary EDID. Read `issues` before drawing conclusions from a status label.

| Evidence | What to check |
| --- | --- |
| `recommended_method` | A method passed the initial checks for this connector. If the value is empty, read `recommendation_error` and `issues`. A first installation needs a current EDID and no unresolved issues. Use `installed_method` to identify an existing installation, even after unplugging the display. Check each entry under `connectors`. |
| `activation` is `enabled` or `rules_loaded` | The service or rule is configured. Check whether it ran and whether the original display was connected. |
| `backup_verified` is false or unknown | A missing or altered archive prevents verification. When access is restricted, run `persist-status` with the trusted administrator CLI. Keep the original archive with its installation record. Another generation’s backup can contain different recovery files even if the EDID matches. |
| The EDID file matches but `apply_verified` is false | Check `issues`, the connection and the trial boot. For systemd and udev, run `sudo "$ew" override-status "$port"`. Read any validation error even if both hashes match. An older EDID can fail current checks, and a cached property can outlast an override. If access is restricted, check `persist-status` with administrator privileges. |
| `activation` is `image_verified` | The generated image was verified during install. Check the running kernel, the boot entry actually selected and the active bytes separately. |
| `firmware_kernel_arg_next_boot` differs from `firmware_kernel_arg_current_boot` | The next boot configuration and running kernel command line differ. Check the chosen kernel and entry. |
| Removal cannot verify the original boot mapping | Check whether the default kernel or boot entry changed. Restore the intended default and retry from the installation that owns the files. Keep its recovery entry and image intact. |
| `firmware_image_verified` or `firmware_kernel_supported` unknown | Inspect the selected releases and the evidence in `issues`. A missing compressor, unsupported image format or missing kernel configuration can prevent verification. |
| `apply_verified` true but a mode is missing | Compare the actual signal totals, GPU and driver limits, cable, adapter, display input settings and compositor. An exact EDID match cannot force a particular mode. |

On a systemd host, check the boot journal for the relevant units.

```bash
sudo journalctl -b -u "edid-wizard-$port.service" -u "edid-wizard-apply@$port.service" -u "edid-wizard-grace-revert-$port.service"
```

## Changing displays on the same port

Remove the [installation](QUICKSTART.md#remove-an-installation) and [undo temporary tests](#undo-a-temporary-override) before connecting another display. A quick swap can hide the disconnect. An override can then mask the new display’s own EDID. Check the original bytes with the intended display connected. Reboot if a firmware mapping or temporary override is still active.

**Keep the same display connected throughout a trial and undo.** Starting a direct trial over an active override saves the EDID Linux is already reporting. Undo can replay that earlier override. The saved bytes and port name cannot identify a different panel hidden by the trial. For a clean test, undo the earlier override first and verify the original EDID.

When the udev helper sees a definite disconnect, it can clear its own override without scanning the port. The installation stays in place. On reconnect, an empty EDID or a mismatch with the saved original blocks a new write. Check `override-status` and `persist-status`. An ordinary or confirmed udev rule can try again when the original display reconnects.

## A one-shot trial did not return

An unconfirmed [one-shot udev trial](QUICKSTART.md#try-udev-on-this-boot) applies once. A disconnect can end it before reboot. If `persist-status --json` shows `oneshot_consumed`, [remove that installation](QUICKSTART.md#remove-an-installation) by its saved ID. Reconnecting or rebooting cannot restart it.

For this boot only, run `verify` and reboot without running `confirm`. The installation record remains. Match its ID and remove it before trying again. To keep the rule for future boots, [confirm it separately](QUICKSTART.md#verify-and-keep) while the live override still verifies on the installation boot.

## The previous installation cannot be verified

If a boot trial reports a damaged backup or changed permissions, keep the current installation ID, the status report and both backups. Check the saved connector and the names of the bootloader and image builder used for the original installation. A different backend cannot safely stand in for the original one.

For a device-event installation, the saved helper must be readable and executable by its owner. Group or other users must not have write access. If a managed file’s permissions changed, automatic recovery can stop to preserve that change. Compare the reported path with a trusted copy before restoring its settings. Do not guess a permission mode or edit the archived record.

If another service or rule would also write to the connector, recovery can stop before restoring the previous installation. Preserve the trial record and both backups. Have an administrator identify which configuration owns the connector and resolve the conflict before retrying recovery.

Check `persist-status` again before continuing. [Removing the current installation](QUICKSTART.md#remove-an-installation) discards the pending replacement and leaves the saved copies available. Removal does not reinstall the previous generation. Check the active override separately.

## A service reload failed during rollback

Run `sudo "$ew" persist-status "$port" --json`. Under `connectors`, look for `service_reload_id` and read `issues`. A nonempty ID means the restored files passed the recovery checks. `retry-service-reload` cannot clear an [interrupted group operation](#undo-a-group-trial).

**If a reload journal remains but no ID is offered**, preserve the journal, installation record and backup archives in place. Older journals can prove a file was absent, but may lack the numeric owner and group IDs (UID and GID) needed to verify a restored file. Have an administrator independently verify the expected owners, groups, permissions, file contents, archive integrity and systemd service state before manual recovery. Do not edit the journal or reuse an old ID.

If an ID is offered, copy it into `recovery` and preview the operation.

```bash
read -r -p "Service reload ID from persist-status: " recovery
sudo "$ew" retry-service-reload "$port" --recovery-id "$recovery" --dry-run
```

If the preview matches the failed operation, confirm it and check the status again.

```bash
sudo "$ew" retry-service-reload "$port" --recovery-id "$recovery" --confirm
sudo "$ew" persist-status "$port" --json
```

The retry asks systemd to reread unit definitions. It checks the saved files and service state before clearing the record. It leaves EDID bytes, boot files and service enablement unchanged. If the ID is absent or the retry fails, preserve the recovery record and inspect the reported issues before making another change.

## The live test is unavailable

A driver can acknowledge an override by updating the EDID property before refreshing the available modes. For each explicit live write, EDID Wizard checks that the connector is unforced and requests one mode scan (`detect`). This includes a live write after staging the same bytes, even when the sysfs EDID already matches. [Check the active mode and picture](QUICKSTART.md#test-on-a-display) before choosing **Keep**. Keeping a trial checks the result without requesting another scan.

A forced connector blocks the scan. If the connector becomes forced during a trial, the override can be cleared while the edited EDID remains active. Keep the backup and verify the restored state after the connector is unforced. Kernel lockdown can block debugfs even for root. Preserve the system’s security settings. Preview firmware separately if supported, or keep the edit offline.

If an edit exceeds 16 blocks, the app checks the driver bound to the selected card. The NVIDIA proprietary driver and `amdgpu` cannot take a larger override. If the driver cannot be identified, keep the file offline until the card and its driver are available. Do not truncate a file to force it through the check. Truncation can break references, checksums and mode declarations.

**Staging can take effect immediately.** `write --stage` writes the override without requesting a mode scan. On Linux 6.1 the EDID property can change as soon as the driver accepts the write. Staging has no countdown. Keep the backup pair, check `override-status` immediately and check again after reconnecting. Use `--dry-run` to preview without writing.

## Installation or confirmation is refused

If a replacement reveals a different display after clearing an old override, the service stops before writing either saved EDID to the newly detected display. Check the actual monitor and connector, save the reported backup and any transaction record, and have an administrator inspect the recorded state before retrying.

- **Installation backup changed or missing.** Keep the original archive for each installation ID at its recorded path. Restore the exact archive from a trusted copy before retrying. An archive from another installation can contain a different prior service or override even when both saved the same original EDID.
- **Missing executable or import.** Use the [root-owned installation](INSTALL.md#administrator-installation) and its full path. Do not pass a user checkout through `sudo PYTHONPATH`.
- **No supported bootloader.** Check the [loader identity and boot targets](INSTALL.md#linux-integration-requirements). An EFI or `bootctl` report naming another loader can rule out GRUB even when `update-grub` is installed. If neither source identifies the loader, the wizard can still check a GRUB configuration. Verify which menu and kernel you boot before relying on that configuration.
- **Unknown kernel support.** The firmware method checks each selected image’s kernel. Provide a matching distribution kernel configuration or headers. A running kernel’s module parameter cannot prove another installed kernel supports the feature.
- **The installer cannot check DRM firmware settings.** A first installation needs a readable, complete kernel command line. A restricted view of /proc may hide this file. Run the check on the Linux host that drives the display. Do not substitute an empty file.
- **A first installation reports an EDID firmware file.** Check `/proc/cmdline` and `/sys/module/drm/parameters/edid_firmware`. The first records boot settings and the second shows the current selection. Clearing the setting after boot can leave the old EDID cached. Linux can match `DP-1` to `DP-10` or use a shared fallback. Boot without the mapping for this port, read the display again and compare it with your saved original.
- **Firmware and active bytes disagree.** Check `firmware_runtime_mapping` in `persist-status`. A value of `false` means the running DRM parameter does not select the expected file. A null value means the app could not observe that mapping or it did not apply. A separate debugfs override can also mask the firmware, even when both contain identical bytes. Restore a temporary override through its original recovery method, then check the display again. A higher-priority firmware file can affect the next boot. Verify the paths named in the diagnostic before proceeding.
- **Ambiguous connector.** The kernel firmware selector uses the connector suffix. Two cards with the same suffix or overlapping names can match. Use a supported per-card method or leave the override offline.
- **Wrong trial boot or ID.** A next-boot trial must be confirmed on its recorded test boot. A one-shot udev rule can be kept only on its installation boot. Check the current record and expected bytes. An obsolete ID cannot authorize a different installation.
- **Invalid trial boot evidence.** Before the first restart the trial boot ID is absent. A damaged ID or one that repeats the installation boot leaves recovery unverified. Keep the installation record and backups. Check `persist-status` and the recovery service log from a working console before retrying. Do not invent a replacement ID.
- **Incomplete transaction or changed files.** Preserve the error output, original backup and recovery paths. Check `/var/lib/edid-wizard` and the paths reported by `persist-status`. Do not delete journals or overwrite unmanaged files to bypass an ownership check. An administrator should reconcile the recorded state and actual files before retrying.

## Save a display that fails validation

Use **Save original** in the status bar for an open display. If the editor cannot open it, use a terminal to capture the exact binary from the connector. Replace the example port and choose a new filename.

```bash
port=card1-HDMI-A-1
edid-wizard read "$port" --raw -o "$HOME/display-capture.bin" --confirm
edid-wizard inspect "$HOME/display-capture.bin" --json
```

Use `read --raw` for diagnosis. It preserves invalid checksums and unresolved references. It can also save cached data from a disconnected port or an active override. An invalid base header may prevent inspection. Keep the file private.

If a message says another base EDID occupies an extension slot, check the block number. In a [documented DisplayPort read failure](https://linux.googlesource.com/linux/kernel/git/torvalds/linux/+/06bb2e5c71e9983519929a8482bea89da6d80ad8), block 2 repeated block 0 and every checksum passed. A file assembled from more than one display can look similar. Read the same connector again and compare the blocks with a known complete capture from that input. A missing extension cannot be recovered by changing a checksum or deleting the duplicate.

Before editing, reconnect the display, check the input settings and any active overrides, then take a normal read. Linux must report a connected port for a normal read. Both read modes reject empty data, partial 128-byte blocks and files over 32,768 bytes. Saving a capture grants no approval to write or install it.

## Editing or sign-in is blocked

- **No space.** Inspect **Expert → Extensions**. A base descriptor requires its own free slot. A full CTA collection cannot accommodate another timing. Use a compatible extension with space or remove an unwanted record after reviewing its references.
- **Unsupported timing or ambiguous record.** Use `inspect --json` to find the physical extension, record index, unresolved references and warnings. Correct the affected record. A draft is an offline design option only.
- **Destination exists.** Choose a fresh filename. The CLI protects existing files and symlink destinations.
- **Session expired or port busy.** Start a fresh `edid-wizard gui --port 0 --no-browser` session from an interactive terminal. Use its private link and read the target again. An old tab cannot authorize the new server.
- **Browser disconnected during a trial.** Reopen the same session and check **Display trial active** or **Trial history**. If the outcome is unknown, choose **Recheck trials**. Read the result before attempting another write. If the server stopped unexpectedly, check `override-status` and the recorded snapshot from the terminal.
