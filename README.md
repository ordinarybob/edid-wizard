# EDID Wizard

EDID Wizard reads, edits and tests the information Linux uses to discover a display’s resolutions, refresh rates, HDR, audio and link capabilities. It can save an EDID file, try a temporary override or configure Linux to load one on future boots. The monitor’s EEPROM stays untouched.

**Start with the connected display.** On Linux, use Python 3.10 or newer. Create a virtual environment in the extracted source directory or, for a wheel, in your working directory.

```bash
python3 -m venv .venv
. .venv/bin/activate
```

For a **source installation**, run this command from the extracted directory.

```bash
python -m pip install ".[gui]"
```

If you have **only a wheel**, use this command instead and adjust the path to your copy. The example files and [installation guide](INSTALL.md#personal-installation) are in the source archive.

```bash
python -m pip install "./dist/edid_wizard-0.3.2-py3-none-any.whl[gui]"
```

After installation, check the version, list the displays and start the editor.

```bash
edid-wizard --version
edid-wizard list
edid-wizard gui
```

Choose **Identify displays** to see monitor names and product IDs alongside the full Linux connector names. Select the intended connector. **Display sources** compares the current EDID, temporary override and saved installation without starting a trial. Choose **Read display** to edit that display.

Choose [**Save original**](QUICKSTART.md#save-the-original) in the status bar and **Download original** before editing. Keep the file private. Linux may already be applying an override. Review the modes and limits for that connector, make a change, then choose **Review changes**. **Apply changes** updates the browser copy. Choose **Export file → Binary (.bin) → Download** to save the reviewed edit. Stop the server with Ctrl+C in its terminal.

To check a saved edit against a display, start with **Read display** and choose **Review file for display → Compare file**. Check the connector, proposed changes and warnings before applying anything to the browser copy. [The quick start](QUICKSTART.md#make-a-change) explains how to keep the original and review a draft.

To try the editor offline, choose **Open file** and select `fixtures/lg-g4-oled.bin`. The example below limits that sample to 100 Hz. Use a fresh output name.

```bash
edid-wizard inspect fixtures/lg-g4-oled.bin
edid-wizard modify fixtures/lg-g4-oled.bin --plan examples/limit-refresh.json -o limited.bin --dry-run
edid-wizard modify fixtures/lg-g4-oled.bin --plan examples/limit-refresh.json -o limited.bin --confirm
edid-wizard diff fixtures/lg-g4-oled.bin limited.bin
edid-wizard validate limited.bin --original fixtures/lg-g4-oled.bin
```

## Choose a workflow

| Goal | Where to start |
| --- | --- |
| Edit a connected display, preview changes and save a copy | [Quick start](QUICKSTART.md) |
| Set up the CLI, web editor, desktop launcher or a boot-time installation | [Installation](INSTALL.md) |
| Add detailed timings, edit CTA or DisplayID, or exchange files with CRU | [Editing and standards](STANDARDS.md) |
| Test a live override, persist it, verify it after reboot or remove it | [Linux trials and recovery](QUICKSTART.md#test-on-a-display) |
| Stage a temporary override and request a mode scan separately | [Staging and reprobe](QUICKSTART.md#stage-a-temporary-override) |
| Install or remove overrides for displays of the same model | [Model commands](INSTALL.md#apply-an-override-by-display-model) |
| Keep original positions in a DAT or INF with missing blocks | [Offline indexed copy](STANDARDS.md#keep-exact-indexed-blocks-in-an-offline-file) |
| Clear a temporary override on an unplugged port | [Disconnected port recovery](TROUBLESHOOTING.md#clear-an-override-on-an-unplugged-port) |
| Remove every saved installation, including unplugged displays | [Review a full reset](QUICKSTART.md#remove-all-saved-installations) |
| Resolve a rejected edit, blank display or mismatch after boot | [Troubleshooting](TROUBLESHOOTING.md) |
| Automate an edit | `edid-wizard catalog --json` and [ordered plans](STANDARDS.md#ordered-edit-plans) |
| Check a field, timing calculation or supported edition | [Public standards evidence](standards/README.md) |
| Build and test a release | [Contributing](CONTRIBUTING.md) |

**Before changing a display**, save its current EDID and arrange another way to reach the machine. A driver can reject a mode, and a panel can go blank even when Linux reports the expected bytes. For a terminal trial, check each existing override and use [the review digest](QUICKSTART.md#test-on-a-display) to require the same override state, candidate and settings. If the editor needs administrator access to install a change, follow the [terminal instructions](QUICKSTART.md#continue-an-installation-in-the-terminal). Use the full connector name from `edid-wizard list`, such as `card1-HDMI-A-1`. A downloaded example or a different monitor’s data is unsuitable as your display’s baseline.

**Several displays** can have independent drafts in the same tab. [Mark an installation for removal](QUICKSTART.md#remove-an-installation) to review it later alongside other changes. **Cancel all** clears the tab's pending work after confirmation. It leaves the displays and installed settings unchanged.

To [test several displays together](QUICKSTART.md#test-several-displays-together), select the changed connectors in **Drafts**. The app checks each original before starting one timed trial. Keep all changes only after checking every picture. Save the recovery path for each display.

The CLI and web editor share one editor and validator. **Quick fix** guides five common changes. **Expert** exposes resolution lists, extensions, data blocks, individual fields and byte-level differences. Unknown records are retained where safe, and unresolved timings can prevent delivery. [Safety principles](PRINCIPLES.md) describe the checks and their limits.

[MIT license](LICENSE) · [Release notes](CHANGELOG.md)
