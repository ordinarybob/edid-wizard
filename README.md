# EDID Wizard

EDID Wizard reads, edits and tests the information Linux uses to discover a display’s resolutions, refresh rates, HDR, audio and link capabilities. It can save an EDID file, try a temporary override or configure Linux to load one on future boots. The monitor’s EEPROM stays untouched.

**Start with the connected display.** From the source directory on Linux, use Python 3.10 or newer.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install ".[gui]"
edid-wizard --version
edid-wizard list
edid-wizard gui
```

Select the connector from the list and choose **Read display**. Choose [**Save original**](QUICKSTART.md#save-the-original) in the status bar and **Download original** before editing. Keep the file private. Linux may already be applying an override. Review the modes and limits for that connector, make a change, then choose **Review changes**. **Apply changes** updates the browser copy. Choose **Export file → Binary (.bin) → Download** to save the reviewed edit. Stop the server with Ctrl+C in its terminal.

If you have only a wheel, follow the [wheel installation steps](INSTALL.md#personal-installation). The example files and guides are in the source archive.

To try the editor offline, choose **Open file** and select `fixtures/lg-g4-oled.bin`. The example below limits that sample to 100 Hz. Use a fresh output name.

```bash
edid-wizard inspect fixtures/lg-g4-oled.bin
edid-wizard modify fixtures/lg-g4-oled.bin --plan examples/limit-refresh.json -o limited.bin --dry-run
edid-wizard modify fixtures/lg-g4-oled.bin --plan examples/limit-refresh.json -o limited.bin --confirm
edid-wizard diff fixtures/lg-g4-oled.bin limited.bin
```

## Choose a workflow

| Goal | Where to start |
| --- | --- |
| Edit a connected display, preview changes and save a copy | [Quick start](QUICKSTART.md) |
| Set up the CLI, web editor, desktop launcher or a boot-time installation | [Installation](INSTALL.md) |
| Add detailed timings, edit CTA or DisplayID, or exchange files with CRU | [Editing and standards](STANDARDS.md) |
| Test a live override, persist it, verify it after reboot or remove it | [Linux trials and recovery](QUICKSTART.md#test-on-a-display) |
| Resolve a rejected edit, blank display or mismatch after boot | [Troubleshooting](TROUBLESHOOTING.md) |
| Automate an edit | `edid-wizard catalog --json` and [ordered plans](STANDARDS.md#ordered-edit-plans) |
| Check a field, timing calculation or supported edition | [Public standards evidence](standards/README.md) |
| Build and test a release | [Contributing](CONTRIBUTING.md) |

**Before changing a display**, save its current EDID and arrange another way to reach the machine. A driver can reject a mode, and a panel can go blank even when Linux reports the expected bytes. Use the full connector name from `edid-wizard list`, such as `card1-HDMI-A-1`. A downloaded example or a different monitor’s data is unsuitable as your display’s baseline.

**Several displays** can have independent drafts in the same tab. To [test them together](QUICKSTART.md#test-several-displays-together), select the changed connectors in **Drafts**. The app checks each original before starting one timed trial. Keep all changes only after checking every picture. Save the recovery path for each display.

The CLI and web editor share one editor and validator. **Quick fix** guides five common changes. **Expert** exposes resolution lists, extensions, data blocks, individual fields and byte-level differences. Unknown records are retained where safe, and unresolved timings can prevent delivery. [Safety principles](PRINCIPLES.md) describe the checks and their limits.

[MIT license](LICENSE) · [Release notes](CHANGELOG.md)
