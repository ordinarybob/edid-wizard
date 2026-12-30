<div align="center">
  <img src="edid_wizard/data/icon.svg" width="64" height="64" alt="EDID Wizard icon">
  <h1>EDID Wizard</h1>
  <p><strong>Inspect, edit, and safely override display EDIDs on Linux</strong><br>
  CLI + local web editor · CRU-compatible · reversible live tests &amp; boot recovery · never touches monitor EEPROM</p>

  <p>
    <a href="https://github.com/ordinarybob/edid-wizard/releases/latest"><img src="https://img.shields.io/badge/release-v0.5.2-6cb6ff" alt="Release v0.5.2"></a>
    <img src="https://img.shields.io/badge/platform-Linux-3b82f6" alt="Platform Linux">
    <img src="https://img.shields.io/badge/python-3.10%2B-3776ab" alt="Python 3.10+">
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-22c55e" alt="MIT License"></a>
  </p>
</div>

---

EDID Wizard reads, edits, validates, and tests the EDID data Linux uses to discover a display’s resolutions, refresh rates, VRR, HDR, audio, and link capabilities. Save edited EDID files offline, try a temporary override on a live screen, inspect what your GPU and TV actually negotiated, or configure Linux to load an override automatically on startup — while keeping your monitor’s hardware EEPROM completely untouched.

### Quick Fix — guided changes for common display problems

![EDID Wizard Quick Fix view loaded with a demo display](docs/screenshots/quick-fix.png)

### Expert Mode — full inspector, CRU-style organizer, and live hex dump

![EDID Wizard Expert Mode showing decoded blocks, resolutions, and live hex dump](docs/screenshots/expert-mode.png)

---

## Built not to strand your display

Editing display settings on Linux shouldn't risk a black screen you can't get back from:

- **Your monitor hardware is never modified.** Overrides live only in Linux software configuration and can be cleared cleanly at any time.
- **Reversible live tests by default.** Testing an edit on a live display runs a 15-second timed trial that automatically reverts if you don't confirm the picture — watched by an independent background process so it still recovers even if the app or desktop crashes.
- **Live active-signal check.** See the resolution, refresh rate, bit depth, color format, HDR, VRR, and link status your display actually negotiated — including a live **Before vs. Active now** comparison during trials that flags silent downgrades before you click Keep.
- **Automatic desktop & signal recovery.** If the display link fails to train, EDID Wizard rolls back immediately, quarantines the bad edit, restores your desktop monitor layout if GNOME/KDE/XFCE turns the output off, and clears temporary overrides automatically if you unplug or swap the monitor.
- **Safe-by-default startup overrides.** Persistent overrides default to automatic next-boot recovery: if you don't confirm the picture after rebooting, Linux automatically restores your previous setup, and keeps a 10-second boot menu visible when firmware overrides are installed (including automatic unhiding on Fedora Workstation, UKI, and `rpm-ostree` systems). You can rehearse recovery beforehand with `edid-wizard rehearse-recovery`.
- **Offline-first & least-privilege.** Reading, inspecting, editing, converting, repairing, diffing, and validating files never require root privileges. On desktop installs with Polkit enabled, the web editor stays unprivileged and prompts only when you test or install a display change.

See [Safety principles](PRINCIPLES.md) and [Troubleshooting](TROUBLESHOOTING.md) for details.

---

## What it does

- **Two modes, one engine:** **Quick fix** guides five common adjustments (refresh rate cap, VRR range, custom resolution, color depth, HDR). **Expert** exposes resolution lists, extensions, data blocks, individual fields, and byte-level diffs. The CLI and local web editor share the same parser, editor, and validator.
- **Friendly CLI workflows:** Plain-English `status` and `inspect` summaries, interactive terminal confirmation (no manual 32- or 64-character hex copy-paste required), structured `--json` output across data and action CLI subcommands (excluding `gui` and internal hooks), quick-fix flags (`--cap-refresh`, `--vrr-goal`, `--limit-color-depth`), automatic placement and timing formula selection (`--target auto`, `--method auto`), and dedicated `convert`, `repair`, `backups`, and `rehearse-recovery` commands.
- **Live negotiated signal readout:** Inspect active resolution, refresh rate, bit depth, color format, HDR, VRR, DSC, and link status in the web editor or with `edid-wizard signal`.
- **One-click desktop workflow:** Launches straight into your browser from the desktop icon with a **Stop server** button and optional Polkit authentication (falling back cleanly to terminal `sudo` commands when unconfigured).
- **Broad display support:** EDID 1.3/1.4, CTA-861, HDMI 2.1 (FRL, VRR, QMS, DSC), HDR10 / HDR10+ / Dolby Vision / HDR Vivid, DisplayID 1.3 & 2.x (including tiled displays), VTB-EXT, and CVT / CVT-RB / CVT-RB2 / CVT-RB3 / GTF timing calculators.
- **CRU compatibility:** Import, inspect, repair, and export `.bin`, `.dat`, `.inf`, and CRU 1.5.3 clipboard/extension formats while preserving unknown blocks where safe.
- **Flexible Linux overrides:** Test live on one or several displays at once, or install startup overrides through `udev`, `systemd`, or early-boot firmware across GRUB, `systemd-boot`, Unified Kernel Images (with Secure Boot awareness), Limine, rEFInd, `rpm-ostree` (Fedora Silverblue, Kinoite, Bazzite), `update-initramfs`, `dracut`, `mkinitcpio`, and `booster`, plus SteamOS safe mode without unlocking the root filesystem.
- **Lightweight:** Pure Python standard library for the CLI; optional Flask for the local web editor (bound to `127.0.0.1` with a private per-launch link).

---

## Quick start

Requires **Linux** and **Python 3.10 or newer**.

### Install

Prebuilt native packages (with CLI, desktop icon, and one-click Polkit authentication preconfigured) and Python packages are available on [GitHub Releases](https://github.com/ordinarybob/edid-wizard/releases/latest):

- **Debian / Ubuntu:**
  ```bash
  sudo apt install ./edid-wizard_0.5.2-1_all.deb
  ```
- **Fedora / RHEL / openSUSE:**
  ```bash
  sudo dnf install ./edid-wizard-0.5.2-1.fc42.noarch.rpm
  ```
- **Fedora Silverblue / Kinoite / Bazzite (`rpm-ostree`):**
  ```bash
  rpm-ostree install ./edid-wizard-0.5.2-1.fc42.noarch.rpm
  ```
- **Arch Linux:** build with the included [`packaging/arch/PKGBUILD`](packaging/arch/PKGBUILD) (`makepkg -si`) after sealing checksums with `packaging/seal-arch.py` (release assets ship pre-sealed).
- **SteamOS / Steam Deck:** install into `/var/opt/edid-wizard` using `--method systemd` or `--method udev` so overrides survive OS updates without disabling `steamos-readonly` — see [SteamOS safe mode](INSTALL.md#steamos-and-steam-deck-safe-mode).
- **From source or Python wheel:**
  ```bash
  python -m pip install "./edid_wizard-0.5.2-py3-none-any.whl[gui]"
  ```

Omit `[gui]` if you only want the command-line tool. For manual root-owned `/opt/edid-wizard` installation or Polkit setup from a wheel, see [Installation](INSTALL.md).

### Launch the local web editor

```bash
edid-wizard --version
edid-wizard list
edid-wizard status
edid-wizard signal
edid-wizard gui
```

1. Choose **Identify displays** to match monitor names to Linux connector names (such as `card1-HDMI-A-1`).
2. Choose **Read display**, then click [**Save original**](QUICKSTART.md#save-the-original) → **Download original** to keep a private backup before editing.
3. Make a change, choose **Review changes** → **Apply changes**, then export or test on the display. Use **Stop server** in the editor (or `Ctrl+C` in the terminal) when finished.

### Try offline with the included sample

Explore the CLI or web editor without touching any connected display using `fixtures/lg-g4-oled.bin` (for file editing only — never apply another monitor’s EDID to your display):

```bash
edid-wizard inspect fixtures/lg-g4-oled.bin
edid-wizard modify fixtures/lg-g4-oled.bin --cap-refresh 120 -o capped.bin --dry-run
edid-wizard modify fixtures/lg-g4-oled.bin --add-resolution 2560x1440@120 --target auto --method auto -o added.bin --dry-run
edid-wizard modify fixtures/lg-g4-oled.bin --plan examples/limit-refresh.json -o limited.bin --confirm
edid-wizard convert limited.bin -o limited.inf --output-format inf --confirm
edid-wizard repair fixtures/lg-g4-oled.bin --repair-checksums -o repaired.bin --dry-run
edid-wizard diff fixtures/lg-g4-oled.bin limited.bin
edid-wizard validate limited.bin --original fixtures/lg-g4-oled.bin
```

Add `--json` to data or action CLI subcommands (excluding `gui` and internal hooks) for machine-readable output (for example `edid-wizard status --json` or `edid-wizard inspect fixtures/lg-g4-oled.bin --json`).

---

## Before changing a connected display

- **Save the display’s current EDID first** and keep another way to reach the machine (such as SSH or a second monitor) when trying unfamiliar timings.
- **Use full connector names** from `edid-wizard list` (for example `card1-HDMI-A-1`). Never use an example file or another monitor’s data as your display’s baseline.
- **Interactive confirmation:** In a terminal, mutating commands show the proposed plan and ask you to confirm directly without copying long hex digests. Optional `--review-sha256` and `--installation-id` flags stay available for scripts that pin an exact preview.
- **Multi-display workflows:** Edit several displays independently in one tab, or run a [group trial](QUICKSTART.md#test-several-displays-together) to test multiple displays together under one timer.

---

## Documentation

| Goal | Guide |
| --- | --- |
| Edit a connected display, preview changes, and save a copy | [Quick start](QUICKSTART.md) |
| Set up the CLI, web editor, desktop launcher, Polkit, or boot installation | [Installation](INSTALL.md) |
| Add detailed timings, edit CTA or DisplayID, or exchange files with CRU | [Editing and standards](STANDARDS.md) |
| Test a live override, persist it, verify after reboot, or remove it | [Linux trials and recovery](QUICKSTART.md#test-on-a-display) |
| Stage a temporary override and request a mode scan separately | [Staging and reprobe](QUICKSTART.md#stage-a-temporary-override) |
| List saved backups or rehearse next-boot recovery | [Check backups and recovery](QUICKSTART.md#verify-and-keep) |
| Install or remove overrides across displays of the same model | [Model commands](INSTALL.md#apply-an-override-by-display-model) |
| Keep original positions in a DAT or INF with missing blocks | [Offline indexed copy](STANDARDS.md#keep-exact-indexed-blocks-in-an-offline-file) |
| Clear a temporary override on an unplugged port | [Disconnected port recovery](TROUBLESHOOTING.md#clear-an-override-on-an-unplugged-port) |
| Remove every saved installation, including unplugged displays | [Review a full reset](QUICKSTART.md#remove-all-saved-installations) |
| Resolve a rejected edit, blank display, or mismatch after boot | [Troubleshooting](TROUBLESHOOTING.md) |
| Automate edits with ordered JSON plans | `edid-wizard catalog --json` and [ordered plans](STANDARDS.md#ordered-edit-plans) |
| Check a field, timing calculation, or supported standard edition | [Public standards evidence](standards/README.md) |
| Run tests and build releases | [Contributing](CONTRIBUTING.md) |

---

[MIT License](LICENSE) · [Changelog](CHANGELOG.md)
