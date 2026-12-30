# Troubleshooting and recovery

## Blank screen after installation

1. If one temporary browser trial is running and the editor tab has focus, press **F8** to request undo. Otherwise let the countdown expire. Leave the terminal or local server running so it can attempt recovery. Do not confirm a blank or unstable picture.
2. Reach the installed system from a working display, text console or existing remote session. For firmware, choose the boot menu’s recovery option when available: **Recovery without EDID** or **Recovery … (no EDID override)** on GRUB/`systemd-boot`, **EDID Wizard Recovery** on Limine or rEFInd, the paired `*-edid-recovery.efi` image on UKI systems, or the previous OSTree deployment on `rpm-ostree` systems. While a managed firmware override is active, EDID Wizard sets a 10-second visible boot menu on GRUB (including Fedora `menu_auto_hide`), `systemd-boot` (including UKI systems), Limine, and rEFInd whenever the menu would otherwise be hidden, skipped, or shorter than 10 seconds—leaving longer timeouts and indefinite waits (`GRUB_TIMEOUT=-1`, `menu-force`, Limine `timeout: no`, rEFInd `timeout 0`, and omitted rEFInd 20 s default) untouched—and clears `menu_auto_hide` on `rpm-ostree` (Silverblue, Kinoite, Bazzite) without rewriting static GRUB timeout. Your original boot menu settings are restored cleanly when the last override is removed. The recovery entry omits the EDID mapping while leaving the saved installation intact so you can inspect or remove it cleanly.
3. For a `persist --grace` trial (the default on systemd hosts), the first boot after installation that reaches the recovery service records the test boot and arms a confirmation deadline timer (`EDID_WIZARD_GRACE_DEADLINE_SEC`, default `300 s` / 5 minutes with a 60-second warning, `0` disables) that reboots automatically into Boot-2 recovery if the trial stays unconfirmed. On Boot 2, the recovery service first unwinds any interrupted connector journal and attempts Tier-1 predecessor restoration or trial removal; if that fails because of a corrupted archive or validation drift, Tier-2 emergency fallback (`--emergency-fallback`) quarantines the broken trial files under `/var/lib/edid-wizard/quarantined-*` (or records `quarantined-incomplete` if cleanup cannot finish) and restores native hardware EDID. For firmware trials, Boot-2 recovery immediately pushes the restored baseline EDID live into `debugfs` when unlocked, or triggers one clean reboot into the rebuilt initramfs when locked down or live restore fails. If recovery still cannot complete, use step 4.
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

To proceed, paste the review digest from this preview (on an interactive terminal, `restore-override "$snapshot" --confirm` also works without `--review-sha256` or a prompt). A changed plan requires a fresh preview. If the operation calls for `--activate`, include it in both commands.

```bash
read -r -p "Recovery review SHA-256 " review
sudo "$ew" restore-override "$snapshot" --review-sha256 "$review" --confirm
sudo "$ew" override-status "$port"
```

If there was no previous override, undo clears the trial override and leaves the driver to supply the EDID. When undo clears a changed, active trial, it requests a mode scan even if the original EDID returns immediately. Repeating the undo after both the native EDID and empty slot have been restored needs no further scan.

**Non-DDC virtual/bridge drivers (such as Linux 6.1 with Bochs).** Whenever `reset` + `detect` leaves an empty `0`-byte EDID on a connected display during automatic live rollback—including non-DDC drivers (`bochs`, `bochs-drm`, `bochs_drm`, `simpledrm`, `simple-framebuffer`, `efidrm`, `vesadrm`, `offb`, `hyperv_drm`, `vkms`) or wedged physical DDC links—EDID Wizard immediately replays the captured pre-trial baseline EDID into `edid_override` so desktop modes stay available. `persist` and `restore-override` refuse to overwrite that replayed baseline; once physical DDC recovers, run `sudo "$ew" clear-override "$port" --dry-run` (or reboot) before installing or restoring. Keep the snapshot pair for reference.

For a live-write snapshot that still owns the override, restoring a previously active override checks the saved bytes against the current display and driver limits. A retry requests a fresh scan even if the EDID already matches. It skips rewriting identical override bytes.

A snapshot from `clear-override` works differently. The connector must expose a readable EDID first. `restore-override` puts the saved override back in the slot and verifies the slot only. It does not request a scan and refuses `--activate`. Check the active EDID and the picture separately.

If the snapshot came from a staged write, reconnect if instructed, or use `restore-override` with `--activate` when the driver supports reprobe. Restoration can refuse a changed device or an unrelated override. Check the connector before retrying.

Before installing a tested change, keep the exported candidate and run `cmp "$HOME/original.bin" "/sys/class/drm/$port/edid"` against the original you saved before testing. Before a new systemd or udev installation, check that `override-status` shows no override. An existing debugfs override also takes precedence over firmware, even when the bytes match. If one is visible, undo it and read the display again. If a previous installation is already active, use its recorded method and check the replacement ID during review.

If restoration fails, keep the backup pair offline and check `override-status`. If it shows no override, reconnect and read the display again. You may still be able to clear an old override that the app can no longer reapply. Only clear an override you recognize and intend to discard.

### Bypass a live override and rescan

If the temporary override caused a blank screen, use a working output, console or remote session. Confirm the connector and override hash from the trial. In the same browser session use **Trial history → Review bypass → Bypass and rescan**. To restore the state that preceded the trial, choose **Review restore → Restore previous settings** instead.

From a terminal, preview the bypass and read the output before continuing.

```bash
sudo "$ew" clear-override "$port" --rescan --dry-run
```

Check both reported hashes and the backup destination. Use the review digest printed by this exact preview (or pass `--confirm` without `--review-sha256` on an interactive terminal and type `CONFIRM`).

```bash
read -r -p "Bypass review SHA-256 " review
sudo "$ew" clear-override "$port" --rescan --review-sha256 "$review" --confirm
sudo "$ew" override-status "$port"
```

This saves both readbacks, clears the live slot and requests one mode scan. The app leaves the graphics stack and startup configuration running. A configured service or firmware override can return on a later event or boot. The app never puts the suspected override back automatically.

Keep the new backup. A valid snapshot can be reviewed later using `restore-override`. If either readback is missing or malformed, the app preserves the available bytes in an offline-only `.recovery.json` capture. **Recovery unverified** means you still need to check the connector, EDID and picture. A changed display, unreadable original or cached copy of the bad override can prevent verification even after the slot was cleared.

To recover several displays together, supply 2 to 16 distinct connector names in the order you want them rescanned. Set `port` and `other` to the full connector names from `edid-wizard list`. Each selected connector must have an override. Leave other screens out of this command.

```bash
sudo "$ew" clear-override "$port" "$other" --rescan --dry-run
```

Check each display, override and backup destination. Keep the same order and use the group’s review digest (or pass `--confirm` without `--review-sha256` on an interactive terminal).

```bash
read -r -p "Group bypass review SHA-256 " review
sudo "$ew" clear-override "$port" "$other" --rescan --review-sha256 "$review" --confirm
```

The command verifies all backups before clearing the first slot. It checks each display again before its scan and verifies recovered displays after the last scan. Check each reported result and each picture. A failure on one display never reapplies a suspect override on another.

For a single readable display, omit `--rescan` from both single-display commands to clear only the slot. To refresh an already empty slot, use `sudo "$ew" reprobe "$port" --dry-run`. Verify that it reports an empty slot, then replace `--dry-run` with `--review-sha256 DIGEST --confirm`. A nonempty slot would start a timed trial of its existing override.

For a plain EDID backup, `edid-wizard restore backup.bin -o recovered.bin --confirm` writes a new file. It makes no device or boot changes. Persistence backups are installation records, distinct from both a plain EDID and a live snapshot.

## Clear an override on an unplugged port

A temporary override can remain in a port’s slot after the display is unplugged. If you need to clear it before connecting another display, use the full DRM connector name from `edid-wizard list`. Set `ew` to your [administrator CLI](INSTALL.md#administrator-installation) and `port` to that connector.

```bash
sudo "$ew" clear-override "$port" --disconnected --dry-run
```

Check the port, override hash and backup directory. The command requires a single unforced port reporting **disconnected**. An unknown status or a cached EDID cannot establish that. Keep the port unplugged during the operation. (In an interactive terminal, `--confirm` works without `--review-sha256`.)

```bash
read -r -p "Disconnected port review SHA-256 " review
sudo "$ew" clear-override "$port" --disconnected --review-sha256 "$review" --confirm
```

This saves the staged bytes in a private `.recovery.json` file and verifies them before clearing the slot. The file contains no display baseline and cannot be used with `restore-override`. The command makes no mode scan and never reapplies the saved bytes. A changed port, connection or override requires a new review. If recovery is unverified, check the current slot with `override-status` before taking another action.

Startup settings can reapply the override on a later event. Check [saved installations](QUICKSTART.md#remove-all-saved-installations) separately. After connecting a display, read it again and check the picture.

## Undo a group trial

**If a group installation or removal appears interrupted**, wait for any running operation to finish. Then run `sudo "$ew" persist-status --json` with `ew` set to your [administrator CLI](INSTALL.md#administrator-installation). Under `connectors`, check `transaction_pending` and `issues` to identify the affected members. The same `group_recovery_path` can also appear on unrelated connectors.

If the group record remains, keep `transaction-group.json` private and in place. It blocks new group operations and prevents startup application, removal, confirmation and automatic recovery for affected members. If another process changed a file, recovery preserves that change and can leave its service disabled. Save the reported service and backup paths. Before rebooting, have an administrator compare the recorded files and service settings with the actual files and enabled units for each member. Do not delete the record to unblock the ports.

**Next-boot installations** have separate installation IDs. Open **Installations** in the status bar or check `persist-status` for every connector. Match each ID and backup path before using its removal command. Removing one installation leaves the others in place. For a set of managed systemd installations, [review all selected removals together](QUICKSTART.md#remove-several-systemd-installations), even with displays unplugged.

**Temporary group trials** use the override snapshots.

During the countdown choose **Undo all** or let the timer expire. If this is the only running browser trial, pressing **F8** with the editor tab in focus requests undo for the whole group. Keep the terminal or browser server running. If you closed the dialog, open **Display trial active** or **Trial history** in the same session. Reloading clears tab drafts, but the server still owns the timer.

If you kept a group or recovery failed, check **each connector**. The browser lists the backup and recovery command under its connector. **Review restore** and **Review bypass** act on one display at a time. Check the result on that screen before continuing. The terminal prints each pair during the trial and identifies failed restores in the error. The browser marks verified displays as restored. Only unresolved displays retain recovery controls.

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
| `override-status "$port" --json` reports `connected` and `active` as `null` | Linux could not determine the connection state. Check the cable and port, then identify and read the display again. A reported override digest describes the staged bytes only. |
| A temporary override is unavailable | Access to the driver’s override slot can be restricted. Check **Display sources** for the separate DRM and installation results. Check the slot with the administrator CLI before assuming that it is empty. |
| A pre-install copy is unavailable | In `persist-status --json`, check the installation ID, `pre_install_sha256`, `backup_verified`, pending work and `issues`. Resolve outstanding recovery steps and refresh **Installations**. |
| `recommended_method` | A method passed the initial checks for this connector. If the value is empty, read `recommendation_error` and `issues`. A first installation needs a current EDID and no unresolved issues. Use `installed_method` to identify an existing installation, even after unplugging the display. Check each entry under `connectors`. |
| `activation` is `enabled` or `rules_loaded` | The service or rule is configured. Check whether it ran and whether the original display was connected. |
| `backup_verified` is false or unknown | A missing or altered archive prevents verification. When access is restricted, run `persist-status` with the trusted administrator CLI. Keep the original archive with its installation record. Another generation’s backup can contain different recovery files even if the EDID matches. |
| The EDID file matches but `apply_verified` is false | Check `issues`, the connection and the trial boot. For systemd and udev, run `sudo "$ew" override-status "$port"`. Read any validation error even if both hashes match. An older EDID can fail current checks, and a cached property can outlast an override. If access is restricted, check `persist-status` with administrator privileges. |
| `activation` is `image_verified` | The generated image was verified during install. Check `firmware_kernel_releases` and `firmware_image_verified` in status. Use the [firmware dry run](QUICKSTART.md#preview-a-firmware-trial-in-the-terminal) to see selected kernel and image paths. Check the running kernel, boot entry and active bytes separately. |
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

A confirmed one-shot can be [replaced by a regular udev rule](INSTALL.md#updating-an-existing-udev-rule). Confirmation requires the original installation and application evidence for that boot, with no pending claim. If the evidence changes, preserve the record, markers and backups. Do not copy a marker from another trial.

## The previous installation cannot be verified

If a boot trial reports a damaged backup or changed permissions, keep the current installation ID, the status report and both backups. Check the saved connector and the names of the bootloader and image builder used for the original installation. A different backend cannot safely stand in for the original one.

For a device-event installation, the saved helper must be readable and executable by its owner. Group or other users must not have write access. If a managed file’s permissions changed, automatic recovery can stop to preserve that change. Compare the reported path with a trusted copy before restoring its settings. Do not guess a permission mode or edit the archived record.

If another service or rule would also write to the connector, recovery can stop before restoring the previous installation. Preserve the trial record and both backups. Identify which configuration owns the connector and resolve the conflict before retrying recovery.

For a systemd or udev replacement, check the boot command line in `/proc/cmdline` and the running value in `/sys/module/drm/parameters/edid_firmware` when present. The [kernel’s firmware selection](https://docs.kernel.org/admin-guide/kernel-parameters.html) can apply to this port directly or through a shared default. It can change after the trial starts. If recovery reports a conflict, leave the recovery service and records intact. Once the separate setting has been resolved, the service can retry on a later boot. Do not remove mappings needed by other displays.

Check `persist-status` again before continuing. [Removing the current installation](QUICKSTART.md#remove-an-installation) discards the pending replacement and leaves the saved copies available. Removal does not reinstall the previous generation. Check the active override separately.

## Reset all is blocked or incomplete

A [reset preview](QUICKSTART.md#remove-all-saved-installations) with a blocked entry cannot authorize removal. Check the named connector with `sudo "$ew" persist-status "$port" --json`. Review ownership, permissions, trial evidence, backup files and any recovery record. Keep the original files in place. A service or rule with an EDID Wizard name can survive the loss of its installation record. The reset reports that path and leaves it untouched. A binary file alone cannot establish ownership. Resolve a missing record, competing rule or interrupted operation before repeating the preview.

A failed removal can leave other removals in effect, including those processed after the failure. Check the outcome for every connector. A removed configuration stays removed. For a failed removal, check its current installation ID, service state and [recovery record](#a-service-reload-failed-during-rollback). If a firmware rebuild failed, verify the boot mapping and image before restarting. A newly discovered installation needs its own review. Repeat the dry run for the remaining set and use the new digest only after checking every entry.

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

- **Live-trial candidate quarantine (`/run/edid-wizard/quarantine/`).** After a `DRM link_status=Bad` rollback or dead-man watchdog crash recovery, EDID Wizard writes `/run/edid-wizard/quarantine/<connector>-<sha16>.quarantine` and blocks retrying that candidate on the same connector until you clear it via CLI (`--clear-quarantine` on `write`, after reviewing timings and link limits) or reboot (clearing `/run`). The web UI does not expose a clear-quarantine control.
- **Volatile live-override disconnect guard.** Committed temporary live overrides also install `/run/udev/rules.d/92-edid-wizard-live-<connector>.rules`, which automatically clears the temporary slot if the monitor is unplugged or swapped and vanishes on reboot.

## Installation or confirmation is refused

If a replacement reveals a different display after clearing an old override, the service stops before writing either saved EDID to the newly detected display. Check the actual monitor and connector, save the reported backup and any transaction record, and have an administrator inspect the recorded state before retrying.

- **Installation backup changed or missing.** Keep the original archive for each installation ID at its recorded path. Restore the exact archive from a trusted copy before retrying. An archive from another installation can contain a different prior service or override even when both saved the same original EDID.
- **Missing executable or import.** Use the [root-owned installation](INSTALL.md#administrator-installation) and its full path. Do not pass a user checkout through `sudo PYTHONPATH`.
- **No supported bootloader.** Check the [loader identity and boot targets](INSTALL.md#linux-integration-requirements). EDID Wizard supports GRUB, `systemd-boot`, Limine, rEFInd, UKIs (when Secure Boot is disabled or `sbctl` local signing keys are configured) and `rpm-ostree`. An EFI or `bootctl` report naming an unrecognized loader rules out GRUB even when `update-grub` is installed. If neither source identifies the loader, the wizard can still check a GRUB configuration. Verify which menu and kernel you boot before relying on that configuration.
- **Unknown kernel support.** The firmware method checks each selected image’s kernel. Provide a matching distribution kernel configuration or headers. A running kernel’s module parameter cannot prove another installed kernel supports the feature.
- **The installer cannot check DRM firmware settings.** A first installation needs a readable, complete kernel command line. A restricted view of /proc may hide this file. Run the check on the Linux host that drives the display. Do not substitute an empty file.
- **A first installation reports an EDID firmware file.** Check `/proc/cmdline` and `/sys/module/drm/parameters/edid_firmware`. The first records boot settings and the second shows the current selection. Clearing the setting after boot can leave the old EDID cached. Linux can match `DP-1` to `DP-10` or use a shared fallback. Boot without the mapping for this port, read the display again and compare it with your saved original.
- **Firmware and active bytes disagree.** Check `firmware_runtime_mapping` in `persist-status`. A value of `false` means the running DRM parameter does not select the expected file. A null value means the app could not observe that mapping or it did not apply. A separate debugfs override can also mask the firmware, even when both contain identical bytes. Restore a temporary override through its original recovery method, then check the display again. A higher-priority firmware file can affect the next boot. Verify the paths named in the diagnostic before proceeding.
- **Ambiguous connector.** The kernel firmware selector uses the connector suffix. Two cards with the same suffix or overlapping names can match. Use a supported per-card method or leave the override offline.
- **Wrong trial boot or ID.** A next-boot trial must be confirmed on its recorded test boot. A one-shot udev rule can be kept only on its installation boot. Check the current record and expected bytes. An obsolete ID cannot authorize a different installation.
- **Invalid trial boot evidence.** Before the first restart the trial boot ID is absent. A damaged ID or one that repeats the installation boot leaves recovery unverified. Keep the installation record and backups. Check `persist-status` and the recovery service log from a working console before retrying. Do not invent a replacement ID.
- **Incomplete transaction or changed files.** Preserve the error output, original backup and recovery paths. Check `/var/lib/edid-wizard` and the paths reported by `persist-status`. Do not delete journals or overwrite unmanaged files to bypass an ownership check. An administrator should reconcile the recorded state and actual files before retrying.

## SteamOS and read-only root filesystems

On SteamOS (Steam Deck) and other non-OSTree systems that mount `/usr` or `/lib/firmware` read-only, EDID Wizard intentionally refuses `--method firmware`. SteamOS uses an A/B read-only root filesystem that replaces `/usr`, `/lib/firmware` and GRUB files on every OS update, so firmware overrides written there would be wiped out or could interfere with updates.

- **Do not run `steamos-readonly disable`.** Keep the root filesystem read-only.
- **Install into `/var/opt/edid-wizard`.** Follow [SteamOS and Steam Deck safe mode](INSTALL.md#steamos-and-steam-deck-safe-mode) so the administrator CLI lives on persistent writable storage.
**Staging can take effect immediately.** `write --stage` writes the override without requesting a mode scan. On Linux 6.1 the EDID property can change as soon as the driver accepts the write. Staging has no countdown. Keep the backup pair, check `override-status` immediately and check again after reconnecting. Use `--dry-run` to preview without writing.

- **Use `--method systemd` or `--method udev`.** Service units under `/etc/systemd/system`, rules under `/etc/udev/rules.d`, overrides under `/etc/edid-wizard/overrides`, installation state under `/var/lib/edid-wizard` and the CLI under `/var/opt/edid-wizard` stay off the read-only root (`--method udev` also writes its apply script under `/usr/local/sbin`, so prefer `--method systemd` if `/usr/local` is read-only or reset on updates).

## Atomic `rpm-ostree` systems (Silverblue, Kinoite, Bazzite)

On `rpm-ostree` systems, both package layering (`rpm-ostree install`) and boot-time firmware changes stage a new OSTree deployment instead of modifying the running root in place.

- **Reboot required.** A newly staged firmware override or removal does not take effect until you reboot into the staged deployment. Run `rpm-ostree status` to verify the pending deployment and its kernel arguments before restarting.
- **Rolling back from a blank screen.** If a firmware trial causes a blank screen or fails to start, choose the **previous OSTree deployment** from the boot menu to boot cleanly without the EDID override. While a managed firmware override is active, EDID Wizard automatically clears Fedora's hidden boot menu (`menu_auto_hide=0` in `grubenv`) without rewriting static GRUB timeout so the previous deployment stays reachable at boot, restoring your original `menu_auto_hide` setting cleanly upon removal. From a working console you can also run `rpm-ostree rollback` to make the previous deployment the default again, then check `persist-status` before retrying or removing the installation.

## Secure Boot and Unified Kernel Images (UKIs)

A Unified Kernel Image bundles the kernel, initramfs and kernel command line inside a single signed `.efi` executable. Rebuilding a UKI changes that binary; if UEFI Secure Boot is enabled and the new image is not signed with an enrolled key, the firmware will refuse to boot it.

- **Why UKI firmware persistence may be refused.** When Secure Boot is enabled and no local `sbctl` signing keys are found (under `/var/lib/sbctl/keys/db` or `/usr/share/secureboot/keys/db`), or when Secure Boot state cannot be verified, EDID Wizard stops rather than creating an unbootable unsigned image.
- **Option 1 — Use `systemd` or `udev` (no UKI rebuild required).** Preview and install with `--method systemd` or `--method udev` instead. These apply the override after boot without touching your UKI or Secure Boot keys (provided kernel lockdown permits `debugfs`).
- **Option 2 — Configure `sbctl` signing keys.** Set up and enroll local `sbctl` keys following your distribution’s Secure Boot guide, verify `sbctl status --json` (and `sbctl verify`), and repeat the firmware dry run. When `sbctl` keys are enrolled (or when Secure Boot is disabled), EDID Wizard saves a paired `*-edid-recovery.efi` recovery image alongside the rebuilt UKI and signs the rebuilt UKI with `sbctl sign` when Secure Boot is active (leaving the untouched recovery copy signed as it originally was).
- **Recovering from a UKI trial.** On `systemd-boot` UKI systems, EDID Wizard automatically raises a hidden, disabled, `0`, or `1`–`9 s` timeout in `loader.conf` to 10 seconds (skipping silently with a warning if `loader.conf` is absent; longer timeouts and `menu-force` stay untouched), and restores your original menu setting cleanly when the last override is removed. If a rebuilt UKI produces a blank screen, select the paired `*-edid-recovery.efi` entry in your boot menu to boot without the EDID override, then check `persist-status` and run `unpersist` if needed.

## Limine and rEFInd recovery entries

- **Limine:** During firmware installation, EDID Wizard adds a managed recovery entry named **`EDID Wizard Recovery (<entry name>)`** (with the EDID kernel argument stripped) and adds a 10-second menu timeout block if `limine.conf` omits `timeout:` or sets an invalid, `<= 0`, or `1`–`9 s` timeout (leaving `timeout: no` and `>= 10 s` untouched). Select that recovery entry at boot if the screen goes blank. Removing the last EDID override automatically removes the recovery entry and managed timeout block.
- **rEFInd:** During firmware installation, EDID Wizard adds a managed **`EDID Wizard Recovery`** stanza to `/boot/refind_linux.conf` without the EDID kernel argument and sets a 10-second menu timeout in `refind.conf` if `timeout` is immediate (`< 0`), invalid, or `1`–`9 s`, while keeping `timeout 0` (indefinite wait), omitted `timeout` (rEFInd's 20 s default), and `>= 10 s` untouched. At the rEFInd menu, highlight your Linux kernel, press **F2** (or **Tab** / **Insert**) to open its sub-options menu, and choose **EDID Wizard Recovery**.
- **Preserve managed marker blocks.** Do not hand-edit or delete the `# BEGIN edid-wizard ...` and `# END edid-wizard ...` comment markers in `limine.conf`, `refind.conf` or `/boot/refind_linux.conf`. EDID Wizard checks that those markers are intact before updating or removing entries. Ensure `limine.conf` and `/boot/refind_linux.conf` are regular files rather than symlinks.

## Save a display that fails validation

Use **File → Save original** (labeled **Save candidate** for an open model profile) for an open display. If the editor cannot open it, use a terminal to capture the exact binary from the connector. Replace the example port and choose a new filename.

```bash
port=card1-HDMI-A-1
edid-wizard read "$port" --raw -o "$HOME/display-capture.bin" --confirm
edid-wizard inspect "$HOME/display-capture.bin" --json
```

Use `read --raw` for diagnosis. It preserves invalid checksums and unresolved references. It can also save cached data from a disconnected port or an active override. An invalid base header may prevent inspection. Keep the file private.

If a message says another base EDID occupies an extension slot, check the block number. In a [documented DisplayPort read failure](https://linux.googlesource.com/linux/kernel/git/torvalds/linux/+/06bb2e5c71e9983519929a8482bea89da6d80ad8), block 2 repeated block 0 and every checksum passed. A file assembled from more than one display can look similar. Read the same connector again and compare the blocks with a known complete capture from that input. A missing extension cannot be recovered by changing a checksum or deleting the duplicate.

Before editing, reconnect the display, check the input settings and any active overrides, then take a normal read. Linux must report a connected port for a normal read. Both read modes reject empty data, partial 128-byte blocks and files over 32,768 bytes. Saving a capture grants no approval to write or install it.

## Recover a file with damaged checksums

Keep the raw capture. In **File → Recover file**, open a copy and check each block number, byte offset and proposed checksum (on the CLI, `edid-wizard repair` is also available alongside `modify --repair-* --draft`, `backups --backup-dir /var/lib/edid-wizard/backups`, and `rehearse-recovery`). For checksum damage, **Download offline draft** is available only if correcting the outer checksums produces a complete file that passes the draft checks. This leaves your open edit and the display untouched.

```bash
edid-wizard inspect "$HOME/display-capture.bin" --recovery --json
edid-wizard modify "$HOME/display-capture.bin" --repair-checksums --draft -o recovered-draft.bin --dry-run
```

Check `can_repair`, the input hash and the proposed changes. Replace `--dry-run` with `--confirm` to write a new binary. Only the final byte of each affected 128-byte block changes. A valid checksum cannot show which data byte was damaged. Compare with a fresh read before reusing any values. If an override deliberately omits blocks, [resolve its defaults](STANDARDS.md#resolving-cru-default-extensions) against the correct original.

## Recover a matching copy or missing final checksum

Choose **Recover file** and check the input hash, the proposed result and the number of matching copies. The tool can extract a single EDID from repeated identical monitor INF documents or matching declared EDIDs in complete CRU slots. It reads the slots as data only. For a binary containing two matching base blocks, the first may declare zero or one extension. The second must be a valid self-contained base. The draft contains that second base alone.

If the final extension has 127 bytes and the rest of the binary is complete, review the proposed final checksum. An absent checksum cannot tell you whether an earlier byte went missing instead. Keep the original and compare the draft with a fresh display read.

```bash
edid-wizard inspect "$HOME/display-capture.bin" --recovery --json
edid-wizard modify "$HOME/display-capture.bin" --recover-copy --draft -o extracted-draft.bin --dry-run
```

Use **Download offline draft** or replace `--dry-run` with `--confirm` to save a separate binary. Conflicting copies, incomplete slots and missing data beyond the single checksum are refused. This recovery never supplies an original display read or a delivery approval.

## Recover an oversized speaker allocation

Use **Recover file** for a CTA speaker allocation longer than three bytes, including one embedded in DisplayID. This option requires valid original checksums. The review shows the exact bytes that would be discarded and the mask of the reserved bits that would be cleared. Expand each affected block to compare the original and proposed bytes.

```bash
edid-wizard inspect "$HOME/display-capture.bin" --recovery
edid-wizard modify "$HOME/display-capture.bin" --repair-speakers --draft -o speakers-draft.bin --dry-run
```

CRU 1.5.3 keeps the low 20 speaker bits. The repair repacks the affected blocks and updates their checksums. If every change is intended, use **Download offline draft** or replace `--dry-run` with `--confirm`. Keep the original capture. Neither short allocations nor damaged checksums qualify for this repair. The recovered file cannot establish what the display supports.

## Desktop authentication or signal telemetry is unavailable

- **Polkit authentication cancelled or policy missing.** If one-click **Test on display** or **Review installation** (**Install** in Expert mode) reports a cancelled prompt, missing/mismatched policy, helper issue, or `pkexec` problem, preview and repair the Polkit policy with `sudo "$ew" install-polkit --dry-run` followed by `sudo "$ew" install-polkit --confirm` (using `/usr/bin/edid-wizard` on native packages, `/opt/edid-wizard/bin/edid-wizard` for manual wheel installs; unavailable on read-only `/usr` hosts such as SteamOS — see [One-click desktop authentication](INSTALL.md#one-click-desktop-authentication-polkit)). For read-only installation status checks, choose **Installations → Verify with Polkit**, or fall back to the printed terminal `sudo` command or an [administrator web session](INSTALL.md#optional-administrator-web-session).
- **Signal telemetry fields show "Not reported".** Proprietary drivers or unprivileged paths without kernel debugfs read access may omit detailed signal telemetry (such as bit depth, color format, HDR, VRR, or DSC) and show **Not reported** in the **Active signal** strip or `edid-wizard signal`. Click **Read hardware link details** in the **Active signal** bar (when available) or inspect `edid-wizard signal card1-HDMI-A-1 --json` (with `sudo` when debugfs access is restricted), and confirm the active mode in desktop display settings or your monitor's on-screen display.

## Editing or sign-in is blocked

- **No space.** Inspect **Expert → Extensions**. A base descriptor requires its own free slot. A full CTA collection cannot accommodate another timing. Use a compatible extension with space or remove an unwanted record after reviewing its references.
- **Unsupported timing or ambiguous record.** Use `inspect --json` to find the physical extension, record index, unresolved references and warnings. Correct the affected record. A draft is an offline design option only.
- **Destination exists.** Choose a fresh filename. The CLI protects existing files and symlink destinations.
- **Session expired, origin blocked, or port busy.** If launched from the desktop icon, open **More → Stop server** in any open EDID Wizard tab before re-launching (or check browser privacy settings if sending `Origin: null` / mismatched origin). From a terminal, start a fresh `edid-wizard gui --port 0 --no-browser` session and use its private link. An old tab cannot authorize the new server.
- **Browser disconnected during a trial.** Reopen the same session and check **Display trial active** or **Trial history**. If the outcome is unknown, choose **Recheck trials**. Read the result before attempting another write. If the server stopped unexpectedly, check `override-status` and the recorded snapshot from the terminal.
