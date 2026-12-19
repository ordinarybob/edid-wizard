# Editing and standards

The web interface and CLI share the same document editor. Run `edid-wizard catalog --json` for the operation names, parameter types, timing methods and code tables in the installed version. A named record in the inspector may have a raw editor only.

The [standards directory](standards/README.md) connects individual fields to published editions, section numbers, local code and independent test cases. It includes the commands to repeat the checks offline. Some entries document restrictions on access or differences between implementations. A passing check covers the listed cases only.

## Choosing the right list

In **Expert**, **All modes** shows where each mode comes from. Use **Resolutions** to edit timing lists, **Extensions** to work with data blocks, and **Fields** for focused changes. Review pending field edits before changing list positions. A resolution may be advertised in several places.

| Area | Supported work |
| --- | --- |
| Base EDID | Inspect identity, version, display size, digital or analog input, feature flags, chromaticity and gamma. Edit detailed descriptors, text, range limits, established timings, standard timings and supported CVT codes. Some encodings require EDID 1.4. |
| Extensions | Add, copy, reorder or remove supported sections. Manage block maps and the HDMI Forum extension count override. Create CTA, VTB-EXT, DisplayID 1.3 or DisplayID 2.0 sections. |
| CTA-861 | Edit revision 3 collections, TV resolutions, preferences, native indicators, detailed timings, 4:2:0 lists and capability maps, audio formats, speaker positions, room configuration, colorimetry, video capability and HDR metadata. CTA can also carry Type VII detailed timings, Type VIII DMT codes and Type X formula timings. Older layouts have narrower editing support. |
| Vendor records | Edit supported HDMI and HDMI Forum capabilities, HDMI VICs, 3D references, FreeSync ranges, Dolby Vision, Dolby audio and HDR10+ data. Preserve unknown layouts. An opaque payload is not evidence of hardware support. |
| Display information (DI-EXT A) | Inspect interface type, per-link clock limits, color depth, orientation, scaling and transfer curves. The editor checks eligible new modes against the original display’s limits. Changing or removing its DI-EXT data prevents device activation. |
| Localized strings (LS-EXT A) | Create, read and edit manufacturer, model and serial text in UTF-8, UTF-16 or UTF-32. Keep numeric identity fields separate. |
| VTB-EXT | Edit version 1 detailed timings, CVT descriptors and standard timings. [VTB-EXT A](https://glenwing.github.io/docs/VESA-EEDID-VTB-EXT-A.pdf#page=16) requires EDID 1.3 or newer. Fill all eight base standard slots before using a VTB standard list. |
| DisplayID | Inspect 1.x and 2.x sections, timing types I through X, DMT and CTA bitmaps, ranges, interfaces, adaptive sync and embedded CTA collections. Edit Type I and VII detailed timings, Type II and VI compact timings, Type III, V, IX and X formulas, timing code lists and bitmaps. Other editors cover identity, display parameters, ranges, adaptive sync, interfaces and tiled topology. |
| Data blocks | Add, replace, duplicate, reorder or remove complete CTA and DisplayID records. Raw replacements include the record header. Unsupported or ambiguous references may block an edit. |

Each physical EDID block is 128 bytes. The base block has four 18-byte slots shared by detailed timings and other descriptors. A CTA collection shares space with its detailed descriptors. A DisplayID section has up to 121 payload bytes including its record headers and has its own checksum inside the EDID block. The editor reports remaining space. Adding a mode to a full list can require moving an existing timing or choosing another compatible extension.

**Open file** loads a complete display, including its identity. **Copy from file** transfers timings, ranges and extension data to the current display. Review the complete diff, including vendor records. The [copy controls](#copying-between-displays) also let you transfer one extension.

### Choose a destination for a new entry

Under **Extensions**, select the CTA section or expand a CTA collection inside DisplayID. Use **CTA controls…** to add a video mode or audio format. In **Destination list**, choose **Automatic**, **New list**, or a record with space. Opening the list first pins the new entry to that record. In **Fields**, the same chooser targets the first physical CTA extension.

For DisplayID, start a Type I or Type VII resolution list from **DisplayID controls…**. In **Resolutions**, choose **All detailed resolutions** to see timings across records or select one record in **DisplayID timing list**. **+ Add**, **Add raw** and **Paste** respect the selection. A record cannot acquire a new revision just to fit incompatible timing flags.

The menus count records from 1. In a CTA plan, `record_index` is the zero-based physical position among **all** records in that collection, including other record types. To start a separate list in `add_video_mode` or `add_audio_format`, pass `create: true` without a record index. Adding a separate record also takes space for its header. A full selected list will never silently redirect the change to a different one.

### Inserting an extension

When you add a CTA block to a display with DisplayID, the new CTA block comes before DisplayID. A new block map can also change the physical indices. Review the extension list again before using a physical index in a later plan step. The editor keeps an existing selection attached to its surviving records.

A [DisplayID 2.1a](standards/displayid/README.md) extension uses the structure byte `0x20`. The 1.3 generation uses `0x12`. New sections use a 121-byte payload including fill. In a mixed document the 1.x sections precede the 2.x sections. Check both sets of timings if you need an older host to find a mode.

Keep Type I detailed timings in 1.x sections and Type VII in 2.x sections. A file can contain both generations in separate sections. If a record is in the wrong generation, the inspector keeps its position and shows the warning. Linux may still read the timing. Remove the misplaced record or recreate it in the correct section, then review the result. You can save a draft during repair. A misplaced record cannot establish support for a new mode or a device trial.

### Convert a timing-only extension

In **Expert → Extensions**, select a CTA revision 3 or VTB-EXT version 1 block. Choose **Convert to VTB** or **Convert to CTA** and review the comparison. The editor keeps the physical block number and every 18-byte detailed timing in order. It updates the block map when present. **Reset block** restores the block from the original document.

Conversion stops if it would discard other descriptors, CTA data or flags, VTB standard or CVT entries, or change native timing assignments or references. A plan uses `edit_list` with `group` set to `extension`, the physical `block` and `action` set to `to-vtb` or `to-cta`. Omit `source`, `source_block` and `index`.

### Convert a TV resolution list

In **Expert → Extensions**, expand the CTA video record and use **Convert to 4:2:0 only** or **Convert to regular TV resolutions**. The entire list changes in place, including in a CTA collection inside DisplayID. Review any updated references and any new color requirements. A reversible encoding change does not prove the display can use the new format.

Expand the resolution count on a video record to add, edit, reorder or remove a single entry in either kind of list. A 4:2:0-only entry can be named in a video preference, but it occupies no position in a 4:2:0 capability map. Removing the last instance of a VIC also removes references that need it. For a reserved code, select the exact row to remove it.

In an edit plan, use `add_video_mode`, `set_video_mode`, `move_video_mode` or `remove_video_mode` with `y420_only` set to `true` for a 4:2:0-only list. Set `record_index` to the data block's zero-based position and `index` to its local row where applicable. A removal also checks `vic` against the selected row. Set `position` to insert or `new_index` to move. To edit the complete list in one operation, use `set_y420_video_modes`. To start another list, use **CTA controls… → 4:2:0-only TV resolutions** or set `create` to `true` with at least one VIC and no `record_index`. Use **Edit** on the record header to replace the whole list. Inside **Show N resolutions**, each **Edit** changes one entry.

A 4:2:0-only list holds 1–30 entries. Resolve reserved or duplicate codes, shared 4:2:0 map entries and HDMI references before converting. The editor checks that a reverse conversion would recover the starting bytes. In a plan, use `edit_list` with `group` set to `video`, `action` set to `to-y420` or `to-video`, the physical `block` and zero-based record `index`. For a collection inside DisplayID, include its `collection_index`.

### Restore or clear a list

Use the list controls in **Resolutions** and **Extensions** to restore an individual entry or a whole list from the original document. A saved extension keeps its original block number through moves and block-map changes. New extensions have no saved source. Use **Reset list** for records that refer to other modes so their references are reviewed together. When other timings have moved, the editor reconnects saved preferences and 4:2:0 capability maps to the surviving modes. A whole CTA reset also updates the shared native timing count and retains Basic Audio when another collection needs it. After a cross-format paste, **Reset block** restores the original CTA revision 3, VTB or DisplayID block at the selected extension’s current position. The editor updates the block map and keeps other edits. If exact restoration would redirect a timing reference or discard protected display data, resolve the conflict first or review a reset of the entire extension list. A sublist reset requires the original block type and revision. Check the comparison for changes to preferences, native flags and references. Clearing a dependent list can require removing its references first.

For an independent TV or audio list in a physical CTA section, open **Record…** and check the original record number before restoring. **Reinsert original list…** can recover a removed list. For a video list with shared references or an embedded CTA collection, select the parent CTA or DisplayID block in **Extensions** and choose **List… → Reset list** in that block. Check the other records before applying, since this restores all data blocks in the section.

To restore a removed base descriptor, select **Base EDID** in **Resolutions**. Under **Display properties**, choose **Restore original monitor name**, **Restore original text serial** or **Restore original frequency limits**. The option appears only when the descriptor is missing, the original has one usable descriptor of that kind and a free slot is available outside the preferred timing.

A plan uses `edit_list` with `group`, `action` and the physical `block` inside `params`. The following operation keeps the first base detailed timing. Other base descriptors keep their roles.

```json
[{"type":"edit_list","params":{"group":"detailed","action":"keep-first","block":0}}]
```

Use `clear` to empty a supported list. Use `reset` with `source` set to the complete saved EDID in hexadecimal. If an extension has moved, supply its original physical block number as `source_block`. Omit it to read the same block number as the destination. A zero-based `index` on a detailed timing reset selects one entry. **Reset** in the main workspace restores the original browser copy. It leaves active overrides and installed configuration alone.

### Localized text

In **Expert → Extensions**, choose **LS-EXT · Localized text** and **+ Add**. Choose a text encoding and enter at least one label. Leave the language and country empty for a neutral entry. If used, that entry goes first. To provide another language in the same block, choose **+ Add text**. Each physical block has 122 bytes for all its string tables, including headers. A long translation may need its own block.

The JSON equivalent below appends a block with Japanese model text. Use `set_localized_strings` to update a table by `extension_index` and zero-based `table`. An omitted field stays unchanged. An empty string clears that field. These rules follow [VESA LS-EXT A](https://glenwing.github.io/docs/VESA-EEDID-LS-EXT-A.pdf). The separate [DI-EXT A](https://glenwing.github.io/docs/VESA-EEDID-DI-EXT-A.pdf) describes display capabilities.

```json
[{"type":"add_localized_table","params":{"language":"JPN","country":392,"encoding":"UTF-16BE","model":"表示器"}}]
```

### DMT timing codes

In **Expert → Extensions**, open **Type VIII timing codes** for CTA or **DisplayID resolution codes** for DisplayID 2.x. Select **Append DMT resolution** or enter the decimal DMT IDs in display order. With **Use two-byte standard timing codes** enabled, the list shows only IDs with an assigned pair. For example, [VESA DMT 59](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=11) describes 1680 × 1050 at 75 Hz. The editor writes `3B` in a one-byte list and `B3 0F` in a new two-byte list. A plan uses `"codes": [59]` and `"wide": true` for the latter. Keep one-byte mode for an ID with no assigned pair.

Before adding a CTA Type VIII code, use the base Established Timing bit or CTA VIC when the editor identifies one for that mode. For other DMTs with an assigned two-byte pair, use an available base Standard Timing slot first.

A [CTA Type VIII record](https://studylib.net/doc/28165048/cta-861.7-final) can hold 29 one-byte codes or 14 two-byte codes. Preference code 254 selects only the first DMT in the first CTA Type VIII record, counting physical and embedded CTA collections in document order. The code list records what the display advertises. Check the modes offered by the Linux driver after a trial.

### DisplayPort compression and color

Look for **DID DisplayPort** in the field list. An external DisplayPort receiver and an embedded panel have different stream and overlap rules. A Type VII timing that needs compression pass-through requires a usable target in a VESA organization block. Leave that block in place when copying, removing or reordering timings. The [DisplayPort checks](standards/displayport/README.md) show how the flags and fractions are stored. An EDID file cannot establish the current physical link rate.

### HDMI audio

In **Expert → Extensions → CTA controls → HDMI audio**, set the stream count and leave the descriptor list empty for multistream audio. New blocks use the short form from HDMI 2.1b Amendment A2 §10.3.3, Table 10-10. Edits retain the count byte in older blocks. In a plan, omit `descriptors` from `set_hdmi_audio` to preserve existing rows or send `[]` to remove them.

For [legacy HDMI 3D audio](https://www.astrodesign.co.jp/english/astro/Update/model/VA-1845/Manual_Ver1_00_UtilitySoft.pdf#page=152), select LPCM or One Bit Audio, 9–32 channels, sample rates and a shared speaker layout. LPCM uses sample sizes. One Bit Audio uses a format-specific byte. For CTA 3D LPCM, use **Add audio format** with format 15 and extension 13, which supports 1–32 channels.

The room speaker mask and the active speaker locations can describe different layouts. For 3D LPCM, provide enough channels for the larger layout. A display might advertise nine active locations and a 9.1.6 mask, requiring 16 channels. The [audio evidence](standards/audio/README.md) identifies the layout and the edition used to interpret it.

### Manual codes in CRU files

CRU displays the encoded DSC chunk value. With DSC enabled, enter 1 KiB for code 0 and 6 KiB for code 5. Entering zero resets an existing code to 0 and leaves a missing field absent.

In **Expert → Extensions**, expand a CTA video list and choose **Add TV resolution** or **Edit**. To start a separate list, choose **CTA controls… → Add video mode** and set **Destination list** to **New list**. In the **VIC** menu, choose an unassigned code to keep an offline draft. You can also set `allow_unassigned` to `true` in `add_video_mode`, `set_video_mode` or `set_y420_video_modes`. The unassigned values are 0, 128 and 220–255 in this CTA edition. To write byte 129, select VIC 1 and set **Native resolution** to **Yes**. Bytes 129–192 are native encodings of VICs 1–64. They cannot be used as independent codes. Replace or remove any unassigned values before using normal export.

In **Expert → Extensions**, expand the audio list in the intended CTA block, including one inside DisplayID. Choose **Add other format…** or **Edit other format…** for an unsupported descriptor. Enter its three bytes in decimal (0–255), without the block header. Review the hexadecimal bytes and choose **Keep as offline draft**. Use the regular audio controls for named codecs such as DRA (extension 7). You can keep an unsupported descriptor unchanged, move it or remove it. Adding, changing or duplicating one blocks checked export and device use.

To edit a complete record, choose **Record… → Edit raw bytes**. A complete CTA record includes its header. For example, `41ff` describes one video byte with an unassigned code. Keep manual values in an explicit offline draft. An unknown video code blocks activation. New uses of the reserved colorimetry bits MD1 through MD3 also block activation. Use **Room configuration** for speaker positions deprecated in the older speaker allocation block.

## Ordered edit plans

A plan is a UTF-8 JSON array. In the browser, open **Expert → Resolutions → Open plan**, select a JSON file or paste the array, then review the combined changes. Use **Back** or **Cancel** to leave the browser copy unchanged. The same plan works on the command line. Each operation sees the result of the previous operation. Failure identifies the step and prevents file output. Use `--plan -` for standard input. Keep individual modifier flags separate from a plan. A plan may contain up to 512 operations and 1 MiB of JSON.

- `type` names an operation. `params` contains its named parameters. Use JSON numbers and booleans. Supply byte fields as hexadecimal strings. In the catalog, `keys` lists the columns of a timing, audio or video row in order. The manual timing object lists types under `fields`. Supply numeric rates, boolean sync polarities and whole pixels or lines for geometry.
- Base EDID is physical block 0. A top-level `extension` selects physical block 1 or higher, counting block maps. Specify the block when several matching sections exist. For a base timing, omit `extension`.
- `record_index` is the zero-based position among all records in the selected collection. A typed CTA operation can use `extension` plus `collection` to select the zero-based DisplayID record containing an embedded CTA collection.
- Document operations such as `move_extension` and `edit_record` take their physical block in `params.index`. For `edit_record`, use `position` for a record and `collection_index` for an optional embedded CTA collection. Use `action` values `add`, `replace`, `move`, `copy` or `remove`. When adding or replacing a complete embedded CTA collection, encode its own references for the resulting order. References in existing collections follow their surviving targets. Read the current layout again after changing block order or maps.

### Choose a DisplayID detailed timing list

In **Expert → Extensions**, use **Resolutions** on the Type I or Type VII record you want. The **DisplayID timing list** selector switches between individual records and the combined view. **+ Add** inserts into the selected list. To start a separate list, choose **DisplayID controls** and the new resolution list option. The first timing and its three-byte record header are added together. Check the encoded timing and review the changes before applying.

For a plan, use `"target": "displayid"` with `program_timing`. Both `program_timing` and `add_displayid_timing` accept `"create": true` for a new list or `"record_index": 0` for the first physical record when it is a detailed timing list. These options are mutually exclusive. Within a selected list, timing positions start at zero. Omitting both options keeps the combined timing order across the section.

The same `record_index` selects a list for `set_displayid_timing`, `remove_displayid_timing` and `move_displayid_timing`. For a copy, `destination_record_index` selects a receiving list with the same timing format and flags. Removing its last timing removes that record. Check the new record numbers before the next operation.

### Try a detailed timing

The supplied [timing plan](examples/add-timing.json) adds 2560 × 1440 at a requested 100 Hz to DisplayID in physical block 3 of the sample. Its first extension is a block map, and the CTA block has only one free byte. Do not assume another file has the same layout.

```bash
edid-wizard inspect fixtures/lg-g4-oled.bin --json
edid-wizard modify fixtures/lg-g4-oled.bin --plan examples/add-timing.json -o timing.bin --dry-run
edid-wizard modify fixtures/lg-g4-oled.bin --plan examples/add-timing.json -o timing.bin --confirm
edid-wizard diff fixtures/lg-g4-oled.bin timing.bin --json
```

The [refresh plan](examples/limit-refresh.json) caps the sample at 100 Hz. The [VRR plan](examples/limit-vrr.json) sets a 48–120 Hz adaptive range, then removes modes above 120 Hz. They demonstrate separate controls. A VRR range by itself does not remove fixed-rate modes.

On DisplayPort and eDP, Linux may derive its variable refresh interval from an EDID 1.4 continuous frequency flag and a range-only descriptor. The same descriptor also limits fixed rates. When narrowing the interval would exclude a retained fixed mode, apply the refresh cap first and then set the narrower interval. Turning variable refresh off clears the flag for that descriptor. This can stop Linux from inferring additional modes. Inspect the resulting mode list before keeping a trial.

A DisplayID Adaptive-Sync descriptor can use zero as its encoded minimum. To turn VRR off in a plan, set both bounds of the VRR goal to zero. A new or changed Adaptive-Sync maximum needs an advertised CVT reduced blanking v3 timing at that nominal rate. An exact refresh cap can remove the matching timing if its actual clock puts it above the ceiling. The editor then checks for a lower matching maximum and removes a descriptor that no longer has one. Check the remaining ranges in the preview.

With HDMI VRR enabled, a zero maximum follows the active progressive timing at 50 Hz or above. A new fixed maximum must be achievable with the advertised timings and link. Fast Vactive can extend that fixed limit when the display also declares negative MVRR support. Driver-inferred modes count when checking Linux activation but cannot justify a higher advertised limit.

An exact VRR request checks the maximum even when the file already lists that value. For HDMI the listed timings and link must support it without rounding up. For DisplayID Adaptive-Sync the corresponding nominal CVT-RB3 timing must exist. A refresh cap can preserve an existing nominal HDMI value such as 144 Hz for 143.988 Hz if support has not fallen. It cannot keep a stale 143 Hz maximum when the fastest eligible timing is only 120 Hz.

An exact HDMI maximum below 100 Hz has to follow the active video mode. For example, a 60 Hz request is unsuitable if Linux can also select a faster eligible mode. Limit the available timings first or choose a supported range. DisplayPort continuous ranges must still contain any fixed modes the driver can use, including fractional companion rates. A 59.94 Hz mode lies below a requested 60 Hz minimum.

A refresh cap can lower the HDMI VRR maximum further than the requested ceiling. On the LG sample, a 143 Hz cap removes the three timings near 144 Hz. The fastest remaining timing supports 120 Hz, so the HDMI VRR maximum falls to 120 Hz. The separate FreeSync and base EDID limits become 143 Hz. An exact VRR request fails if the display data cannot support it. See the [HDMI checks](standards/hdmi/README.md).

### Timing methods and units

`program_timing` targets `base`, `cta`, `vtb` or `displayid`. Set `replace_index` to replace an existing detailed timing, or `position` to insert one. The interactive editor shows the encoded totals, porches, sync widths, pixel clock and resulting rate before commit.

- **Automatic PC**, **Automatic HDTV** and **Automatic CRT** choose a matching reference mode at the requested rate. When no reference fits, PC and HDTV use CVT-RB and CRT uses CVT. **Native PC** and **Native HDTV** keep the normal-rate geometry while changing the clock.
- **Exact** and **Exact reduced** keep the original sync polarities when replacing a timing with separate sync. Override them with `"polarity": [true, false]` for positive horizontal and negative vertical sync. **Exact CRT** derives its pulse widths and polarities from CVT.
- The four methods ending in `-standard` preserve the entered width and target the requested refresh, following [CRU’s timing options](https://www.monitortests.com/forum/Thread-Custom-Resolution-Utility-CRU). For the rounding rules in [VESA CVT 1.2](https://glenwing.github.io/docs/VESA-CVT-1.2.pdf) and [GTF 1.1](https://glenwing.github.io/docs/VESA-GTF-1.1.pdf), choose `cvt`, `cvt-rb`, `cvt-rb2` or `gtf`. Check the resulting width as well as the rate.
- Native DisplayID Type X with `cvt-rb2` accepts `min_vblank_us` of 460 or 300. The shorter interval requires interface support. CTA Type X RB2 uses 460 µs. For either RB2 or RB3 with an alternate minimum, activation requires a matching signal in the original display data. The editor reports when calculated blanking falls short of the request.
- DisplayID Type X can specify CVT reduced blanking version 3. With standard blanking intervals, 1920 × 1080 at 60 Hz requires 133.367 MHz. The extra 350 parts per million and rounding up to the next kHz put the delivered rate slightly above 60 Hz. An exact 60 Hz limit excludes this timing. See the [timing examples](standards/timing/README.md).
- Pixel clocks are in kHz in plans and **Fields**. Base and CTA detailed descriptors use 10 kHz increments up to 655,350 kHz. DisplayID Type I also uses 10 kHz increments, up to 167,772,160 kHz. Type VII uses 1 kHz increments up to 16,777,216 kHz. These are encoding limits. Check the display’s actual limits and the resulting rate after the timing generator rounds a request.
- In **Expert → Fields**, DisplayID SDR brightness is separate from the panel’s native luminance and CTA HDR values. A field marked **unspecified** supplies no evidence for a new claim. Check the [SDR brightness example](standards/displayid/README.md#native-luminance-and-sdr-brightness) before changing a range.
- Stereo declarations are specific to a signal. Native DisplayID stereo timings need a matching generation of the stereo interface record. A display range alone cannot authorize a new stereo format for activation. See [stereo and tiled displays](standards/displayid/README.md#stereo-and-tiled-displays).
- For an interlaced preset, specify full-frame dimensions and the field rate. Review both field and frame information. A strict refresh limit uses actual signal rates and their applicable alternates. For example, 60.32 Hz exceeds a 60 Hz cap even if a menu rounds it to 60. Linux can also generate a slightly faster alternate. The alternate for VICs 6 and 7 is about 60.002 Hz, so an exact 60 Hz limit removes those entries.
- The legacy HDMI TMDS clock uses 5 MHz steps through 340 MHz. Zero leaves the clock unspecified. Deep Color and dual-link DVI require an explicit legacy clock. The Forum maximum character rate covers rates above 340 MHz, in 5 MHz steps through 600 MHz. Zero leaves the legacy limit in effect. A Forum limit of 600 MHz cannot by itself authorize 297 MHz if the legacy limit is 225 MHz. Higher TMDS rates require SCDC.
- The FRL and DSC FRL fields use codes 0–9. Zero disables the corresponding link mode. Codes 1–6 indicate 9, 18, 24, 32, 40 and 48 Gbit/s. [HDMI 2.2](https://www.hdmi.org/spec/hdmi2) adds 64, 80 and 96 Gbit/s. [Linux DRM](https://kernel.googlesource.com/pub/scm/linux/kernel/git/torvalds/linux/%2B/141b164bbe186423e295b139e40e8e2d11cf1341/drivers/gpu/drm/drm_edid.c#6170) maps codes 7, 8 and 9 in both fields to four lanes at 16, 20 and 24 Gbit/s each. Keep each at or below the original value and DSC FRL at or below FRL. The GPU, driver, cable and display must all support the actual link.
- DSC slice selections use catalog codes. `set_dsc_max_chunk_bytes` takes `chunk_kb` from 1 through 64 KiB for the total compressed line. The six-bit code stores the size minus one. An input of 0 resets the code without adding a missing field. A present code of 0 means 1 KiB when DSC is enabled. The displayed decoded size is also available in bytes.
- HDMI VRR uses a 1–48 Hz minimum and an explicit 100–1023 Hz maximum, or a zero maximum that follows the video modes. Zero for both fields disables the range. AMD FreeSync uses a separate encoding. HDR brightness values are quantized. Check the values represented by the saved bytes.

### SDR brightness in DisplayID

This example adds the brightness range from [DisplayID 2.1a, page 146](standards/displayid/README.md#native-luminance-and-sdr-brightness) to an empty DisplayID 2.x section at physical block 1. It is an example for offline review. Use measured data from the actual panel for a display override.

```json
[
  {
    "type": "set_displayid_brightness",
    "extension": 1,
    "params": {
      "create": true,
      "min_sdr_luminance": 5,
      "max_suggested_sdr_luminance": 500,
      "max_boost_sdr_luminance": 1500
    }
  }
]
```

Values are in cd/m² and must be exactly representable in half precision. For an existing record, use its zero-based `record_index` when the section contains more than one. Omit unchanged fields. For example, `"clear_max_boost_sdr_luminance": true` clears only boost. A value and its clear flag cannot be supplied together.

### Manual timing and vertical total

With `"method": "manual"`, supply each axis’s front porch, sync width, polarity and one of total, blanking or back porch inside `manual`. Use horizontal pixels and full-frame vertical lines. For an interlaced EDID descriptor, use even vertical active, front porch and sync counts and an odd vertical total. Provide one frequency source, either `refresh_hz` alongside `method`, or `h_rate_khz` or `pixel_clock_khz` inside `manual`.

In a manual timing dialog, **Calculate from** chooses the frequency you want to hold. Changing it after editing uses the current calculation. Correct an invalid input before switching. Check the resulting pixel clock at the precision of the receiving descriptor. In the calculator, a 1080-line interlaced timing still uses 1080 as the full-frame height. When switching scan modes, inspect the vertical front porch, sync width, total and field frequency. The raw descriptor editor uses encoded field units instead.

The [vertical total example](examples/vertical-total.json) adds a 1920 × 1080 timing to the sample’s DisplayID list. The **Vertical total calculator (QFT)** takes both refresh rate and pixel clock. It determines the vertical total, so omit the vertical total, blanking and back porch. An interlaced total uses an odd number of full-frame lines.

- **Keep entered pixel clock** is the default. With 2,200 pixels per line, 297,010 kHz and a 60 Hz target, the result is 2,250 lines at about 60.002 Hz.
- **Trim clock to target refresh** sets `"adjust_pixel_clock": true` inside `manual`. It keeps those 2,250 lines and selects the lowest clock step that reaches 60 Hz. In this example the result is 297,000 kHz and exactly 60 Hz.

Run `edid-wizard modify fixtures/lg-g4-oled.bin --plan examples/vertical-total.json -o vertical-total.bin --dry-run` to review this change without writing a file.

## File interchange and CRU

[Custom Resolution Utility](https://www.monitortests.com/forum/Thread-Custom-Resolution-Utility-CRU) manages Windows display overrides through the registry. EDID Wizard applies overrides through Linux DRM or firmware. It does not edit the Windows registry, restart Windows drivers, create executable installers or flash a monitor.

| Format | Read | Write |
| --- | --- | --- |
| `bin` | Complete binary EDID, including `.edid` files | Binary EDID |
| `dat` | Compatible Phoenix or EEdit byte tables | Complete addressed table by default. Optionally use CRU default extensions as described below. |
| `txt`, `hex`, `csv` | Supported hexadecimal byte encodings | Spaced rows, contiguous hex or one CSV row per block. Only TXT and CSV allow optional CRU default extensions. |
| `inf` | Monitor `EDID_OVERRIDE` data | Monitor override text, without signing or installation |
| `exe` | Recognized CRU installer EDID slot, up to eight blocks | No |

An import never executes the source file. Input files are bounded to 4 MiB. A complete EDID has up to 256 physical blocks including the base. Use `--input-format` when automatic detection is ambiguous. Choose `--output-format` explicitly when converting files. A filename suffix alone does not change the encoding.

A text or CSV byte table can begin with the hexadecimal column numbers `00` through `0F` in order. Remove other unrecognized headings first.

Supply one complete display at a time. CRU 1.5.3 has eight physical slots, including the base. Keep files within that limit for use in CRU. Ordinary import requires every declared block starting at zero. The editor rejects mixed displays, missing slots and invalid checksums.

Block maps list physical extension types. [EDID 1.3](https://glenwing.github.io/docs/VESA-EEDID-A1.pdf#page=7) uses a map at block 1 for multiple conventional extensions and a second at block 128 when needed. [EDID 1.4](https://glenwing.github.io/docs/VESA-EEDID-A2.pdf#page=16) makes maps optional and can store data at block 128 even with a first map. Mapped documents end by block 254. The HDMI Forum count override uses the first three data bytes in a CTA extension at block 1 and keeps the base extension count at one. It is available with two or more data extensions. Removing the last additional extension also removes the override. The legacy HDMI record belongs in the first CTA extension, which may follow a block map. The HDMI Forum record follows it immediately. The SCDB form requires physical block 1.

```bash
edid-wizard modify fixtures/lg-g4-oled.bin --output-format dat -o sample.dat --confirm
edid-wizard modify sample.dat --input-format dat -o roundtrip.bin --confirm
cmp fixtures/lg-g4-oled.bin roundtrip.bin
```

### Resolving CRU default extensions

A [Windows INF override](https://learn.microsoft.com/en-us/windows-hardware/drivers/display/overriding-monitor-edids) can leave some extension blocks to the monitor. Linux needs the actual bytes. Use **Resolve defaults** only when you know the missing blocks were intentional. A file cut short at a block boundary can look the same.

1. Read the display or open a complete original from the same display and input. Start with an unedited copy. A live read may already include an override.
2. Choose **Expert → Resolutions → Resolve defaults** and select the **CRU override file**. The override must contain base block 0. Its manufacturer, product code, numeric serial and manufacture date bytes must match the original.
3. Check **Restored from the original** and the full diff. Each listed extension comes from the same physical position in the original. For example, if the override declares three extensions and supplies only blocks 0 and 2, the editor copies blocks 1 and 3. Applying the result changes only the browser copy.

For the CLI, replace both input names with your own files. Preview first, then use `--confirm` in place of `--dry-run` to save a new file.

```bash
edid-wizard modify original.bin --resolve-defaults override.inf -o complete.bin --dry-run
```

Use this action on its own. Add `--json` to read the restored positions in `restored_blocks`. The result contains a fixed copy of the data. If the original changes, resolve the override again. Ordinary export and device checks still apply.

### Export a CRU file with default extensions

Ordinary DAT, TXT and CSV exports include every block. Leave the optional boxes unchecked for a self-contained file. To omit selected extensions, start with the complete original from the same display and input. Change the desired settings. In **Review export**, choose **Phoenix (.dat)**, **Text (.txt)** or **CSV (.csv)** under **File format**. Under **Use original extensions in CRU**, select the positions to omit. CRU leaves these positions to the Windows driver. Check the list again after moving a block. Changing the file format clears the selection.

For example, on a three-extension original, this change to the base gamma leaves blocks 1 and 3 to CRU.

```bash
edid-wizard modify original.bin --gamma 2.3 --output-format dat \
  --default-extension 1 --default-extension 3 -o transfer.dat --dry-run
```

With those choices the DAT includes the edited base, a blank 128-byte position for block 1 and the original block 2. It ends before block 3. CRU 1.5.3 addresses seven physical extensions, counting any block map. You can select only eligible blocks unchanged at their current original positions. An HDMI Forum extension count above one requires the first CTA block to stay explicit. The editor checks cross-block references and verifies that [resolving the file](#resolving-cru-default-extensions) against the original reproduces every reviewed byte and exactly the selected positions.

Use `--json` to compare `default_extensions`, the complete binary’s `sha256` and the partial text file’s `output_sha256`. Replace `--dry-run` with `--confirm` after review. Use `txt` or `csv` in place of `dat` and change the output name for the other text formats. The same positions stay blank or are omitted. BIN, HEX and INF export always require every block. Linux cannot activate a partial file. `resolved_can_activate` describes the complete candidate against that original. Read the connected display again before use. Keep both the original and the complete binary because CRU can normalize fields and a different monitor or input may supply different data.

### Copying between displays

To copy one detailed timing, choose **Copy** from that row’s menu and **Paste** in the destination block. The clipboard stays in this tab. A different display or wire format opens a manual review with the copied geometry. For example, a Type VII clock of 148,501 kHz becomes 148,510 kHz in Type I. Confirm the resulting rate and sync settings before applying.

In the resolution calculator, **Copy timing** takes the encoded result of the values in the open dialog. You can then cancel without changing the document. In another timing dialog, **Paste timing** fills the manual fields, with compatible stereo, border and preference settings. DisplayID Type I and VII also share the picture aspect when you keep the copied width and height. Use **Edit raw fields** for composite sync. The selected display keeps its own image dimensions, including when you append a timing from another display. Check any color flags at the destination. **Reset** returns to the values at dialog open. The row menu’s **Paste here** keeps the destination’s display settings and copies the signal geometry. Neither method writes to the display.

To copy between open displays, choose **Expert → Resolutions → Copy resolution set**. Switch to the destination draft or open another file in the same tab. Choose **Paste resolution set** and review the full diff before applying. The clipboard holds the source as it was when you copied it. It uses the source’s choice of name and serial fields while keeping the destination’s text, product identity and HDMI physical address. Use **Clear copied set** or reload to empty this clipboard. To undo a paste that was your first edit, use **Reset**. If you had already applied other edits, open **History** and choose **Review and restore** on the entry immediately before the paste.

In **Expert → Resolutions → Copy from file**, the default keeps the local name and serial text when present. **Match fields in source file** omits either field when the source omits it. Both choices use only the destination’s text. The CLI applies the copy before other modifier flags. Add `--match-descriptors` to match the source’s field choices.

```bash
edid-wizard modify local.bin --copy-resolutions other.dat -o copied.bin --dry-run
```

For a single block, choose **Expert → Extensions → Copy** on a CTA revision 3, VTB or DisplayID section. Open the destination and choose **Paste here** to replace a physical block or **Paste as new** to append it. Review before accepting. The copy stays in this tab until you clear it or reload. **Duplicate** works in the current document.

In a plan, use `copy_extension` with the complete source EDID as hexadecimal in `params.source`, its physical block number in `params.source_index` and the replacement block in `params.index`. Omit `index` to append. The `copy_resolutions` operation takes the same complete source and an optional `match_descriptors` boolean. Both operations retain known local identity and HDMI physical address fields. A transfer stops if the destination lacks space or a reference would point to a different timing. For linked modes, copy the resolution lists together.

### Copying one or more indexed extensions

Open the complete destination and start with its original bytes. In **Expert → Resolutions → Copy extensions**, select a file containing extension blocks only. Use one or more indexed `EDID_OVERRIDE` rows in the same INF section, or a 16-column DAT table with ascending physical offsets. Block 1 begins at `0080`. Each DAT block requires eight consecutive rows. Gaps between whole blocks leave the corresponding destination extensions in place.

Use this CLI option by itself. Add `--json` to obtain the sorted `copied_blocks`. Review the new bytes, then replace `--dry-run` with `--confirm` to save them to a new file.

```bash
edid-wizard modify local.bin --copy-extensions extensions.dat -o copied.bin --dry-run
```

Every supplied block needs an existing destination with the same physical index, type and version. Supported types are CTA revision 3, VTB version 1 and supported DisplayID sections. Check the donor independently because a partial file cannot establish display identity. The editor keeps local identity and HDMI addressing, checks linked references and reviews the set together. For files containing block 0, use a complete import or **Resolve defaults** as appropriate.

### Copying an extension-only INF

Use **Expert → Extensions → Copy from INF** on an existing block. Select an INF with exactly one binary `EDID_OVERRIDE` row for that physical block and no base block. The row cannot establish which display it came from. Check the source and review the diff before applying. The transfer keeps local identity and HDMI addressing. It requires the same block type and version, either CTA revision 3, VTB version 1 or supported DisplayID. If a timing reference depends on a missing source block, use a complete source EDID.

In the CLI, supply the physical block number after the filename. Use this option on its own. After review, replace `--dry-run` with `--confirm` to save a new file.

```bash
edid-wizard modify local.bin --copy-inf-extension override.inf 1 -o copied.bin --dry-run
```

## What the checks establish

Inspection can expose damaged binary extensions and unknown data. Normal export checks structure, references, timing inventory and limits relative to the source. An intentional `--draft` export still requires valid framing and references. A draft may describe a hypothetical display. Keep it separate from installation files. A saved binary has no persistent approval flag.

For a new signal, the editor checks the original scan and clock limits. A static DisplayID range can constrain blanking and interlace. An adaptive refresh range alone cannot establish support for a fixed timing. On an [EDID 1.4 discrete display](https://glenwing.github.io/docs/VESA-EEDID-A2.pdf#page=28), you can rearrange the listed signals. During activation, each additional timing and each explicit fractional companion must have support in the original display data. This also applies to declarations that generic Linux DRM skips. Widening a descriptor or changing the continuous frequency flag in the candidate cannot supply new evidence of support.

For the established 1152 × 870 timing at 75 Hz, [Linux DRM](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_edid.c.html#628) can use 1152 × 864 instead. The inventory retains the declared Macintosh mode. Validation also accounts for the Linux mode’s 108 MHz clock. An interlaced timing can be present in the EDID and absent from the driver’s mode list.

Where a timing is stored also matters. [Generic Linux DRM v6.19](standards/linux/README.md#how-linux-interprets-video-modes) reads a 20-byte Type VII timing in a native DisplayID 2.x block but skips its CTA-carried form. Leaving the CTA entry unchanged during a gamma edit exposes no new mode. Moving or copying it into native DisplayID can expose a new mode even when every timing byte is identical. If that mode exceeds the uncompressed HDMI link budget, the file can still pass normal export while activation is refused.

The refresh limit uses the encoded rate. For example, a nominal 60 Hz mode may run slightly above 60 Hz. When the generic Linux reader could reintroduce such a mode through frequency inference, the editor also restricts inference. Review the complete timing list before applying the cap.

For DisplayID 2.x, new range and interface records must keep the reserved bits clear. A CTA 4:2:0 video list or capability map that identifies supported timings requires a zero minimum 4:2:0 pixel rate in the interface record. Removing that restriction while retaining a global 4:2:0 depth may broaden support. [The DisplayID checks](standards/displayid/README.md#interface-depth-and-restricted-420-modes) cover physical and embedded CTA collections.

A device change independently checks the connected display. For new HDMI modes, the bandwidth check considers an uncompressed 8-bit signal and explicit 4:2:0-only transmission. It does not predict a negotiated compression ratio, higher color depth, DisplayPort lane configuration, cable quality, GPU policy or an actual picture. [Safety principles](PRINCIPLES.md) and [troubleshooting](TROUBLESHOOTING.md) explain the consequences.

After clearing a temporary override, `override-status` can show a connected port with no readable EDID. It reports the stored override separately and marks it inactive. If the snapshot contains a prior override, [verify that the same display reports a readable EDID](TROUBLESHOOTING.md#undo-a-temporary-override) before trying to restore it.

For reference, see [VESA standards](https://vesa.org/vesa-standards/) and the [Linux EDID documentation](https://docs.kernel.org/admin-guide/edid.html). For an independent decoding and conformance check, use [edid-decode](https://manpages.debian.org/unstable/edid-decode/edid-decode.1.en.html) with `edid-decode --check timing.bin`. A warning on the original may predate your edit.
