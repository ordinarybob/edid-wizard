# Installation

Use Linux with Python 3.10 or newer and its `venv` support. Work from the extracted source directory unless you already have a wheel. The CLI needs only the Python standard library at runtime. The local web editor adds Flask.

To check the published timing and format examples before installation, run `python3 -I -B standards/check.py .` from the extracted source directory. The source archive includes the [reference data](standards/README.md). You can use the application wheel on its own.

## Personal installation

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install ".[gui]"
edid-wizard --version
edid-wizard --help
```

For a **local wheel**, create and activate the environment as above. Replace the install line with the following, adjusting the path to your copy.

```bash
python -m pip install "./dist/edid_wizard-0.4.0-py3-none-any.whl[gui]"
```

Omit `[gui]` for the CLI alone. Extract the source archive for the documentation, example plans, desktop launcher and offline sample. In later sessions, activate the same environment or run `.venv/bin/edid-wizard` directly. Run `python -I -m edid_wizard --version` to check the installed package even from a directory containing another source copy.

### Local web editor

Run `edid-wizard gui` in a terminal. It listens on `127.0.0.1` and opens the browser with a private, per-launch sign-in link. Use `edid-wizard gui --no-browser` to print the full link in an interactive terminal and open it yourself. This also works if the usual browser launcher fails. Keep it private. Opening the plain address alone shows a sign-in page in a fresh session. Use `edid-wizard gui --port 0` to choose an available port.

Keep the terminal open during a display trial unless using the desktop launcher below. Closing the tab leaves the server running. Use **Stop server** in the web editor (or press Ctrl+C in the terminal) to stop it after a trial ends. A standard user can edit, inspect and export. When [one-click desktop authentication](INSTALL.md#one-click-desktop-authentication-polkit) is configured, the standard web editor can also run live trials and startup changes; otherwise, export the reviewed binary and follow the [terminal trial](QUICKSTART.md#test-on-a-display) or [installation handoff](QUICKSTART.md#continue-an-installation-in-the-terminal) with the root-owned CLI below.

### Optional desktop entry

The [launcher](examples/edid-wizard.desktop) sets `Terminal=false` and `Exec=edid-wizard gui --port 0`, so clicking the desktop icon opens the web editor directly in your browser on an available port with no leftover terminal window. Use the **Stop server** button in the web editor to shut it down when finished (running `edid-wizard gui` from a terminal still supports Ctrl+C). Your desktop may find an older system copy even after you activate a virtual environment in the terminal. With your personal environment active, check the exact executable you want the desktop to use.

```bash
launcher="${VIRTUAL_ENV:?Activate your personal environment first}/bin/edid-wizard"
printf '%s\n' "$launcher"
"$launcher" --version
```

Check that the version is `0.4.0`. From the extracted source directory, copy the template only if you have no personal entry yet.

```bash
entry="$HOME/.local/share/applications/edid-wizard.desktop"
if [ ! -e "$entry" ] && [ ! -L "$entry" ]; then
    mkdir -p "$HOME/.local/share/applications"
    install -m 0644 examples/edid-wizard.desktop "$entry"
fi
```

For both new installations and upgrades, edit `~/.local/share/applications/edid-wizard.desktop` in place. Set [`TryExec`](https://specifications.freedesktop.org/desktop-entry/latest/recognized-keys.html) to the absolute path printed above. In [`Exec`](https://specifications.freedesktop.org/desktop-entry/latest/exec-variables.html), use that same path followed by ` gui --port 0`, and keep `Terminal=false`. Double-quote the executable path on the `Exec` line if it contains spaces. Keep `gui --port 0` and any existing options outside the quotes. Use the literal path without `~` or shell variables. Leave other customizations intact.

## Administrator installation

Prepare a trusted, non-editable wheel for privileged operations. Systemd, udev and next-boot trials require an interpreter and package available at boot. The installer checks ownership, permissions, path and an isolated import. A working personal virtual environment can fail these checks.

Build as your normal user in a clean copy of the source. You can skip the build if you already have a trusted 0.4.0 wheel.

```bash
python -m pip install build
python -m build
```

For a new installation under `/opt`, run the following from the directory containing `dist/`. Inspect the wheel and destination before granting admin privileges. Use your system’s root-owned Python 3 executable if it differs from `/usr/bin/python3`.

```bash
sudo /usr/bin/python3 -I -m venv /opt/edid-wizard
sudo /opt/edid-wizard/bin/python -I -m pip install --no-index --no-deps ./dist/edid_wizard-0.4.0-py3-none-any.whl
sudo /opt/edid-wizard/bin/python -I -m edid_wizard --version
sudo /opt/edid-wizard/bin/edid-wizard grace-revert --help
```

For recovery, the app shows the absolute path to a root-owned launcher when available. Otherwise it uses `/opt/edid-wizard/bin/edid-wizard`. If you installed elsewhere, substitute your trusted administrator path in the printed commands.

Keep the interpreter and installed package root-owned and free from group or other write access. Choose a local path available early in boot, outside home directories, temporary storage and removable media. Never add a user-writable checkout to root’s `PYTHONPATH`. Keep the installation in place while its boot services, overrides or recovery entries are in use. Before moving or removing it, remove those configurations with the same version that installed them and verify the result.

### One-click desktop authentication (Polkit)

To run live display trials and startup installations from the unprivileged web editor without starting a root web session, install the Polkit policy using the root-owned CLI:

```bash
ew=/opt/edid-wizard/bin/edid-wizard
sudo "$ew" install-polkit --dry-run
sudo "$ew" install-polkit --confirm
```

With Polkit configured, live trials prompt once and cache desktop authorization for roughly 5 minutes in your session, while startup or boot changes always ask for your password. If Polkit is not configured or unavailable, the web editor falls back to terminal `sudo` commands.

### Updating an existing udev rule

For connector-specific card events, the rule checks `/sys/class/drm/CONNECTOR/connector_id`. On older kernels without the attribute it needs `/bin/grep` and a readable [DRM atomic state listing](standards/linux/README.md#filtering-hotplug-events) for that card. If neither identifies the connector, the event is ignored. Use systemd for startup and check the display manually after reconnecting on these systems.

Updating the package leaves installed rules in place. Older rules can treat a change in content protection or privacy screen state as a reconnect. Do not edit an installed rule by hand. Its contents are checked against the installation record.

Use this procedure for an ordinary udev rule or a **confirmed** [one-shot trial](QUICKSTART.md#try-udev-on-this-boot). Finish any pending boot trial first. Keep the same display, installation directories and way of starting the helper, through systemd or directly from udev. Substitute your connector and reviewed candidate below. On a systemd host, `persist` arms next-boot trial recovery (`--grace`) by default; add `--no-grace` to **both** commands only after confirming this candidate live on the current boot (or with `--allow-untested` when independent recovery is available).

```bash
ew=/opt/edid-wizard/bin/edid-wizard
port=card1-HDMI-A-1
sudo "$ew" persist "$port" "$HOME/candidate.bin" --method udev --dry-run
```

Check the connector, active and proposed EDID hashes, planned files and recovery settings. Match **Replaces installation** to your saved 32-character ID. Stop if it is absent or different. Copy the 64-character digest after `--review-sha256` from this same preview. The ID identifies the existing installation. The digest checks the edit and options you reviewed.

```bash
read -r -p "Previous installation ID " previous
read -r -p "Replacement review SHA-256 " review
sudo "$ew" persist "$port" "$HOME/candidate.bin" --method udev \
  --previous-installation-id "$previous" --review-sha256 "$review" --confirm
```

For a confirmed one-shot, leave out `--oneshot` on both commands. The installer saves the old rule, helper and confirmation evidence before installing a regular udev rule. It leaves the live EDID alone. To start a fresh one-shot after an unconfirmed trial has run, [remove the used trial](QUICKSTART.md#remove-an-installation) by ID and check the original display again.

Save the new installation ID and keep both backup archives. A failed update attempts to restore the previous installation. With `--grace`, recovery can also restore it on a later boot if you leave the replacement unconfirmed. Explicit removal ends that recovery and leaves the connector without a saved override.

### Apply an override by display model

Use `persist-model` to stage the same change for all connected displays with the same manufacturer and product code. Supply a separate **unedited** binary original and a complete candidate edited from it. Different serial numbers match. For individual connectors, use the [single](QUICKSTART.md#configure-a-boot-trial) or [group](QUICKSTART.md#stage-several-displays-for-the-next-boot) commands.

```bash
ew=/opt/edid-wizard/bin/edid-wizard
sudo "$ew" persist-model "$HOME/original.bin" "$HOME/candidate.bin" --dry-run
```

Check the model in the preview. On Linux, EDID Wizard matches `CID1234-12-34-56` only to displays with
device ID `CID1234` and company ID `12-34-56`. The company ID comes from the original EDID’s first CTA
Product Information Data Block (PIDB) or a DisplayID 2.x Product Identification record. Missing or conflicting
company IDs block CID model matching.

Check the original, active and candidate hashes for each connector. Each recipient needs a fresh display read. The active EDID must be the saved original or the exact override from a verified, settled installation. A disconnected matching installation, unrelated override or stale read blocks staging. Finish any recovery rehearsal on a matching display first. Replacing active firmware also requires its exact running mapping and a candidate compatible with both EDIDs.

The command prepares each candidate from that display’s original, then shows the changes from the active EDID.
Check which earlier changes the replacement will undo. Timing or extension edits transfer the set together.
A panel whose original matches the source byte for byte receives the complete candidate. For other panels,
the wizard retains each panel’s identity and base dimensions and uses its local HDMI address when transferring
HDMI data. Review calibration, capabilities and any removed HDMI data for each display.

If a panel’s original EDID differs from the source original, use the
[single-display procedure](QUICKSTART.md#configure-a-boot-trial) to review changes to receiver-specific fields
such as the DisplayID primary use case. Even if that panel already reports the proposed use case, copying the
source timings could replace its modes.

When some extensions should come from each individual panel, add `--default-extension N` to **both** the preview and confirmation. Repeat it for each unchanged physical position from 1 through 7. Supply two complete files. Each selected block must remain byte-identical to that panel’s original. Check all unselected changes and timing references. A missing or incompatible block stops the plan. Changing the selection requires a new review even when all the bytes happen to match.

By default, the command keeps existing methods and prefers a joint systemd trial for multiple compatible displays. Check the method, boot targets and paths. **Atomic group** uses one systemd transaction for 2 to 16 changes. **Sequential** applies separate transactions in the order shown. A failure stops the sequence and leaves earlier successes in place. Check each outcome and `persist-status` before rebooting.

Only a verified preview with changes supplies a review digest. A blocked preview shows mode `none`.
The JSON model report sets `review_sha256` to `null` for a blocked review, an empty plan or a failed operation.
After a failure, check each result and repeat the preview before retrying.

Copy the digest from the reviewed preview. Changing the files, methods or recipients requires a fresh preview.

```bash
read -r -p "Model installation review SHA-256 " review
sudo "$ew" persist-model "$HOME/original.bin" "$HOME/candidate.bin" --review-sha256 "$review" --confirm
```

Save each installation ID, backup path and recovery command. Each trial requires systemd recovery and [separate verification and confirmation](QUICKSTART.md#verify-and-keep) after checking the picture on the first trial boot. Unconfirmed trials attempt recovery at the following boot.

To remove this model’s saved overrides, use the same unedited original. Removal checks the original in each verified backup, including disconnected displays. Check each installation ID and path before using the new removal digest. For firmware, also confirm the kernel mapping and every listed boot target. If the verified inventory has no matching installations, the preview reports no changes and supplies no digest. Stop there. Missing or damaged evidence is an error.

```bash
sudo "$ew" unpersist-model "$HOME/original.bin" --dry-run
```

```bash
read -r -p "Model removal review SHA-256 " review
sudo "$ew" unpersist-model "$HOME/original.bin" --review-sha256 "$review" --confirm
```

Removal leaves backups in place and does not change the live picture. Review the results before rebooting.

### Share a model change in one file

A model profile contains the complete original and edited EDIDs, including any serial numbers and identifying data. Share it only with the intended recipient. It also records which extension positions each receiver should supply. The file contains no executable installer or approval.

```bash
"$ew" export-model "$HOME/original.bin" "$HOME/candidate.bin" -o "$HOME/model.json" --dry-run
```

If needed, repeat `--default-extension N` for the selected unchanged blocks. Check the model and file hashes before replacing `--dry-run` with `--confirm` to save a new file. On the receiving system you can inspect the file without administrator access.

```bash
"$ew" inspect "$HOME/model.json"
```

In the browser, choose **Open file** and use automatic format detection. The editor opens the complete edited EDID as an offline document. Check the model, the file’s original and edited EDID hashes and the listed default positions. Each position still contains the source panel’s data. **Copy from file** can use these resolutions in a separate edit. Opening or copying a profile never selects a display for installation.

To use each recipient’s own default blocks, start a fresh installation review.

```bash
sudo "$ew" persist-model --profile "$HOME/model.json" --dry-run
```

For removal, preview the managed installations of the same model.

```bash
sudo "$ew" unpersist-model --profile "$HOME/model.json" --dry-run
```

Review all recipients and follow [the same confirmation procedure](#apply-an-override-by-display-model) using the digest for that operation. Keep `--profile` and its path in the confirmation command. The receiving machine checks its own displays and backups. Removal leaves the backups available.

### Optional administrator web session

The installation above provides the CLI. To use **Test on display** or **Review installation** directly from the browser, also install the web dependencies. As a normal user with the same Python version, [download the wheels](https://pip.pypa.io/en/stable/cli/pip_download/) into a new directory.

```bash
python -m pip download --only-binary=:all: --dest web-wheels "./dist/edid_wizard-0.4.0-py3-none-any.whl[gui]"
```

Review the files, then [install from the local directory](https://pip.pypa.io/en/stable/cli/pip_install/) and start the server in a private, interactive terminal.

```bash
sudo /opt/edid-wizard/bin/python -I -m pip install --no-index --find-links ./web-wheels "edid-wizard[gui]==0.4.0"
sudo /opt/edid-wizard/bin/edid-wizard gui --port 0 --no-browser
```

The root server always leaves browser launch to you. Open its private link in your ordinary browser on the same computer. Anyone with that link can request privileged actions. Stop the server with Ctrl+C when finished.

## Linux integration requirements

| Action | What Linux must provide |
| --- | --- |
| List connectors | DRM connector directories under `/sys/class/drm` |
| Read a display | A connected port and readable EDID. For diagnostics, `read --raw` can also save complete cached blocks on a disconnected port. |
| Temporary test | Root access, writable debugfs `edid_override` and sysfs `status` endpoints, a connected display with readable EDID, a connector whose force setting reads `unspecified` and a driver that can refresh modes |
| systemd or udev | The live override prerequisites, the relevant service manager and the boot-available installation above |
| Firmware | A supported boot configuration, selected kernels with `CONFIG_DRM_LOAD_EDID_FIRMWARE=y`, and a supported initramfs generator with inspectable output |
| `persist --grace` | A working systemd boot, boot IDs, persistent state and the checked recovery interpreter |

Firmware support covers editable Type #1 entries for active systemd-boot and grubby, plus supported GRUB configurations using `update-grub` or `grub-mkconfig`. The image adapters use `update-initramfs`, `dracut`, `mkinitcpio` or `booster`. Depending on image compression, verification may also need `zstd`, `lz4` or `lzop`. Ambiguous boot targets, unsupported layouts such as a unified kernel image without a separate initrd, and unverified kernel support stop the firmware operation.

The wizard checks the EFI `LoaderInfo` variable first. If it provides no usable identity, the wizard checks the current boot loader’s **Product** in `bootctl status`. The wizard selects systemd-boot only when EFI or a successful `bootctl status` identifies it. Even if `bootctl` fails or times out, a partial report naming systemd-boot rules out GRUB. If the check identifies an unsupported loader such as rEFInd or Limine, firmware installation stops even when GRUB tools are installed.

The wizard can check a GRUB configuration when the loader identifies itself as GRUB or when neither source identifies a loader, as on some BIOS systems. Installed tools and a valid local menu cannot prove that GRUB started this system or that the next boot will use that menu. Match the [reviewed boot targets](QUICKSTART.md#configure-a-boot-trial) to the entry you actually use before installing.

Check the boot options for `drm.edid_firmware=` or `drm.edid-firmware=` after `--`. Linux passes these arguments to init, but a loadable DRM module can still pick them up. Even an empty assignment or one for another display can replace the entire list. The wizard leaves init arguments untouched and stops firmware installation until you resolve the conflict. Check the normal and recovery entries before retrying.

The [NVIDIA modesetting interface](https://github.com/NVIDIA/open-gpu-kernel-modules/blob/620.85.02/src/nvidia-modeset/kapi/interface/nvkms-kapi.h#L41) and [AMD Display Core](https://github.com/torvalds/linux/blob/v7.3/drivers/gpu/drm/amd/display/dc/dc_ddc_types.h#L181-L182) each have a 2,048-byte EDID buffer. EDID Wizard limits overrides on the NVIDIA and amdgpu drivers to 16 blocks including the base EDID. It checks the selected card’s driver before applying or restoring a larger file. You can still save a valid larger file offline. The [connector property can update before the driver accepts all the bytes](https://github.com/torvalds/linux/blob/v7.3/drivers/gpu/drm/amd/display/amdgpu_dm/amdgpu_dm_helpers.c#L1248-L1280). Check the active mode on the intended output before keeping a trial.

Use the [quick start](QUICKSTART.md) to preview and test before installation. See [troubleshooting](TROUBLESHOOTING.md) if a capability check fails.

## Uninstall

1. Undo any temporary [single](TROUBLESHOOTING.md#undo-a-temporary-override) or [group](TROUBLESHOOTING.md#undo-a-group-trial) trials and stop the web server with **Stop server** in the web editor (or Ctrl+C in a terminal) after recovery finishes.
2. If you used startup overrides, keep the administrator CLI installed. Run `sudo /opt/edid-wizard/bin/edid-wizard persist-status --json` and check every installation, including unplugged displays. Remove [one installation](QUICKSTART.md#remove-an-installation), [selected systemd installations](QUICKSTART.md#remove-several-systemd-installations) or [all reviewed installations](QUICKSTART.md#remove-all-saved-installations). Reboot, check the picture and repeat the status check. Resolve any discovery error, remaining installation, [interrupted operation](TROUBLESHOOTING.md#undo-a-group-trial) or [pending service reload](TROUBLESHOOTING.md#a-service-reload-failed-during-rollback) before removing the CLI.
3. If you installed the Polkit policy, remove it before uninstalling the administrator CLI:

```bash
ew=/opt/edid-wizard/bin/edid-wizard
sudo "$ew" uninstall-polkit --dry-run
sudo "$ew" uninstall-polkit --confirm
```

4. If you installed the optional launcher, remove your copy of `~/.local/share/applications/edid-wizard.desktop`. Run the applicable commands below. Check the package path at each prompt. Substitute your own virtual environment paths if needed.

```bash
.venv/bin/python -I -m pip uninstall edid-wizard
sudo /opt/edid-wizard/bin/python -I -m pip uninstall edid-wizard
```

You can remove a dedicated virtual environment once it contains nothing else you need. Keep backups private. Uninstalling the package leaves saved files and recovery archives in place, including the default `/var/lib/edid-wizard/backups` directory.
