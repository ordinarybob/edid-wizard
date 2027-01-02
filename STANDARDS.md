# Editing and standards

The web interface and CLI share the same document editor. Run `edid-wizard catalog --json` for the operation names, parameter types, timing methods and code tables in the installed version. A named record in the inspector may have a raw editor only.

The [standards directory](standards/README.md) connects individual fields to published editions, section numbers, local code and independent test cases. It includes the commands to repeat the checks offline. Some entries document restrictions on access or differences between implementations. A passing check covers the listed cases only.

**Read the physical display before applying a change.** A complete checksum only verifies a block's arithmetic. A reader can return a valid block twice or stop before the final timing section. Confirm the display identity, block map and extension count. An advertised link rate cannot show that a cable or receiver trained successfully. A base DisplayPort range can coexist with several DisplayID ranges. See [HDMI capture tests](standards/hdmi/README.md) and [DisplayPort receiver examples](standards/displayport/README.md).

## Choosing the right list

In **Expert**, **All modes** shows where each mode comes from. Use **Resolutions** to edit timing lists, **Extensions** to work with data blocks, and the collapsible **Inspector** pane for read-only details (**Hex dump** starts collapsed). Edits apply through modal **Edit** dialogs; a resolution may be advertised in several places.

| Area | Supported work |
| --- | --- |
| Base EDID | Inspect identity, version, display size, digital or analog input, feature flags, chromaticity and gamma. Edit detailed descriptors, text, range limits, established timings, standard timings and supported CVT codes. Some encodings require EDID 1.4. |
| Extensions | Add, copy, reorder or remove supported sections. Manage block maps and the HDMI Forum extension count override. Create CTA, VTB-EXT, DisplayID 1.3 or DisplayID 2.0 sections. |
| CTA-861 | Edit revision 3 collections, TV resolutions, preferences, native indicators, detailed timings, 4:2:0 lists and capability maps, audio formats, speaker positions, room configuration, colorimetry, video capability and HDR metadata. CTA can also carry Type VII detailed timings, Type VIII DMT codes and Type X formula timings. Older layouts have narrower editing support. |
| Vendor records | Edit supported HDMI and HDMI Forum capabilities, HDMI VICs, 3D references, FreeSync ranges, Dolby Vision, Dolby audio and HDR10+ data. Preserve unknown layouts. For activation, keep the relative order of retained private parts for each vendor and block type across all collections. In CTA revisions before 3, keep any nonzero bytes before detailed timings in their original location and visibility, or remove that data. If a receiver reads a record across that boundary, keep the overlapping timing bytes intact as well. |
| Display information (DI-EXT A) | Inspect interface type, per-link clock limits, color depth, orientation, scaling and transfer curves. The editor checks eligible new modes against the original display’s limits. Changing or removing its DI-EXT data prevents device activation. |
| Localized strings (LS-EXT A) | Create, read and edit manufacturer, model and serial text in UTF-8, UTF-16 or UTF-32. Keep numeric identity fields separate. |
| VTB-EXT | Edit version 1 detailed timings, CVT descriptors and standard timings. [VTB-EXT A](https://glenwing.github.io/docs/VESA-EEDID-VTB-EXT-A.pdf#page=16) requires EDID 1.3 or newer. Fill all eight base standard slots before using a VTB standard list. |
| DisplayID | Inspect 1.x and 2.x sections, timing types I through X, DMT and CTA bitmaps, ranges, interfaces, adaptive sync and embedded CTA collections. Edit Type I and VII detailed timings, Type II and VI compact timings, Type III, V, IX and X formulas, timing code lists and bitmaps. Other editors cover identity, display parameters, ranges, adaptive sync, interfaces and tiled topology. |
| Data blocks | Add, replace, duplicate, reorder or remove complete CTA and DisplayID records. Raw replacements include the record header. Unsupported or ambiguous references may block an edit. |

Each physical EDID block is 128 bytes. The base block has four 18-byte slots shared by detailed timings and other descriptors. A CTA collection shares space with its detailed descriptors. A DisplayID section has up to 121 payload bytes including its record headers and has its own checksum inside the EDID block. The editor reports remaining space. Adding a mode to a full list can require moving an existing timing or choosing another compatible extension.

**File → Open file** loads a complete display, including its identity. **Import / Copy / Plan… → Copy from file** transfers timings, ranges and extension data to the current display. Review the complete diff, including vendor records. The [copy controls](#copying-between-displays) also let you transfer one extension.

When setting the base manufacturer code to `CID`, include all three manufacturer ID bytes in the first CTA Product Information Data Block (PIDB) or supply a DisplayID 2.x Product Identification record. An embedded CTA record counts. The product name is optional.

For [Linux model matching](INSTALL.md#apply-an-override-by-display-model), all reported CID company IDs must agree.
With company ID `12-34-56`, the model selector is `CID1234-12-34-56`. The seven-character CRU device ID stays
`CID1234` and the monitor INF uses `MONITOR\CID1234`. EDID Wizard derives the selector from the original EDID
in a profile. The `edid-wizard-model-v1` file format is unchanged.

### Enter a CRU device ID

In **Expert → Resolutions → Display properties → Device ID…**, enter the three-letter manufacturer followed by four hexadecimal digits, for example `DEL40A8`. Review both parts of the ID together. The numeric and text serials stay separate. In a `set_manufacturer_id` plan set `manufacturer_id` to the seven characters and `cru_device_id` to `true`. The ordinary three-letter control still requires uppercase letters. A CRU device ID with reserved manufacturer codes requires explicit permission (`allow_nonletters` in a plan) and stays offline.

### Choose which properties to include

In **Expert → Resolutions**, select **Base EDID**, expand **Four descriptor slots**, and open **Display properties → Include properties…**. Edit the frequency limits, monitor name and text serial independently. A name or text serial holds 1–13 printable ASCII characters. The numeric serial is a separate field.

Each included property needs one of four descriptor slots. Detailed timings come first, followed by other occupied descriptors. Remaining slots go to frequency limits, then the name, then the text serial. The preview names any requested values that cannot fit. Resolve duplicates under **Four descriptor slots** before using this form.

Unchecked or omitted values stay with this document in the browser tab. Reopen **Include properties…** to use them. **More → History → Review and restore** brings back a reviewed selection. **Reset** in the form restores the values at opening. Resetting the browser copy returns to the original EDID. Files and device changes carry only the properties in the EDID.

The default preserves required properties and the range formula. **Use Windows CRU-compatible property rules** rebuilds a fitted range from the five limits. This replaces any secondary GTF or CVT formula and requires a maximum clock in exact 10 MHz steps. If the descriptor is omitted, its original formula stays available in the tab. The option sets continuous frequency in EDID 1.4 only when a range fits and clears default GTF on older revisions. Review both the descriptor and the flag. Enabling it cannot establish display support. Removing a required EDID 1.3 name or range this way creates an offline draft. Restore both before checked export or activation.

In a plan, use `set_property_inclusion`. List the requested keys in `include`. Supply `name`, `text_serial` and `limits` for new values. The five limits are minimum and maximum vertical Hz, minimum and maximum horizontal kHz and the maximum pixel clock in MHz. List any overflow keys in `omit` in priority order. The operation refuses a mismatch. Set `cru_inclusion` to `true` for CRU’s range encoding and frequency flag behavior. A plan contains no browser history.

### Inspect and edit display color management

In **Expert → Resolutions → Base EDID → Display properties → Four descriptor slots**, choose **Edit** on a
display color management descriptor or **Add color management** in an unused slot. EDID 1.3 still needs
its monitor name and range. Keep the first slot for the preferred timing.

The [VESA DCM standard][dcm] applies to EDID 1.3 and 1.4. Only tag `F9h` with version `03h` and the defined
header is decoded. Other versions stay as raw bytes. Enter the display’s measured a3 and a2 values for
red, green and blue in steps of 0.01 from −327.68 to 327.67. **Inspector** and `inspect` show decimal values.
The JSON `dcm_coefficients` pairs use signed hundredths in RGB order, so −0.21 appears as −21.

For a plan, use `set_display_color_management` with `slot` (browser slot number minus one), `red_a3`, `red_a2`,
`green_a3`, `green_a2`, `blue_a3` and `blue_a2`. Supply all six as decimal values. Review before applying.

[dcm]: https://vesa.app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/file/93518923918

### Choose a destination for a new entry

Under **Extensions**, select the CTA section or expand a CTA collection inside DisplayID. To change an existing record, use its own **Edit** control. When room or speaker-location data appears more than once, select the individual record. A single decoded record also opens with its current values from **CTA controls…**. Use **CTA controls…** to add a video mode or audio format. In **Destination list**, choose **Automatic**, **New list**, or a record with space. Opening the list first pins the new entry to that record. (In **Expert → Extensions**, open the target collection first.)

At 31 TV resolutions, 30 4:2:0-only resolutions or 10 audio formats, the list’s **Add** button is disabled. You can still edit entries. If the extension has space, choose **New list** as above. For 4:2:0-only entries, **CTA controls… → 4:2:0-only TV resolutions** starts a new list directly.

For DisplayID, start a Type I or Type VII resolution list from **DisplayID controls…**. In **Resolutions**, choose **All detailed resolutions** to see timings across records or select one record in **DisplayID timing list**. **+ Add**, **Add wire timing** and **Paste** target the selected list. If its timings contain extra bytes, both add buttons are hidden. Start a separate list for new timings. **Paste** into the extended record requires a timing copied from the same document with a matching descriptor layout. A record cannot acquire a new revision just to fit incompatible timing flags.

The menus count records from 1. In a CTA plan, `record_index` is the zero-based physical position among **all** records in that collection, including other record types. To start a separate list in `add_video_mode` or `add_audio_format`, pass `create: true` without a record index. Adding a separate record also takes space for its header. A full selected list will never silently redirect the change to a different one.

### Inserting an extension

When you add a CTA block to a display with DisplayID, the new CTA block comes before DisplayID. A new block map can also change the physical indices. Review the extension list again before using a physical index in a later plan step. The editor keeps an existing selection attached to its surviving records.

For [HDMI](standards/hdmi/README.md), place all DisplayID extensions after the last physical CTA extension. Include each in the HDMI Forum extension count override (HF-EEODB) or list it in a block map. The first map ends at block 127. To map later extensions, use a second map at block 128.

Checked export and activation reject new violations of these rules. The editor identifies HDMI from the base EDID, a DisplayID 1.x HDMI-A or HDMI-B interface, or a legacy HDMI vendor record in a physical CTA extension. An embedded vendor record alone is insufficient. These layout checks exclude displays identified as DisplayPort in the base EDID or DisplayID. Activation retains the original display’s requirements even if an edit removes its HDMI identification.

The editor’s HDMI compatibility profile covers CTA, block map and DisplayID extensions. Within DisplayID it recognizes Type I timings (`0x03`) and VESA DMT bitmaps (`0x07`). You can preserve other records with a warning that HDMI sources may ignore them. For sections containing only Type I timings, VESA DMT bitmaps or both, the editor recommends CTA when every signal fits an 18-byte descriptor and the section has no parsing warnings. Check the preferred timing separately. The editor avoids suggesting a conversion for the 1,250-line interlaced VIC 39 because a Linux detailed timing can read back as 1,251 lines.

A [DisplayID 2.1a](standards/displayid/README.md) extension uses the structure byte `0x20`. The 1.3 generation uses `0x12`. New sections use a 121-byte payload including fill. In a mixed document the 1.x sections precede the 2.x sections. Check both sets of timings if you need an older host to find a mode.

Keep Type I detailed timings in 1.x sections and Type VII in 2.x sections. A file can contain both generations in separate sections. If a record is in the wrong generation, the inspector keeps its position and shows the warning. Linux may still read the timing. Remove the misplaced record or recreate it in the correct section, then review the result. You can save a draft during repair. A misplaced record cannot establish support for a new mode or a device trial.

### Convert a single DisplayID section

In **Expert → Extensions**, open **Block actions… → Convert to DisplayID 2.0** on an eligible `0x12` section. The document must have exactly one DisplayID section with a 121-byte data area and a section count of zero. The first record must start with a preferred Type I detailed timing. All timing records must use revision 0 or 1, progressive scan, no stereo and a defined aspect code. Other permitted records include revision 0 embedded CTA collections (`0x81`) and cleanly mappable `0x00`→`0x20`, `0x01`→`0x21`, `0x09`→`0x25`, `0x0F`→`0x26`, and `0x12`→`0x28` records.

The editor converts Type I to Type VII in place. It preserves the timing order, sync settings, embedded CTA records and exact pixel clocks. Horizontal and vertical totals cannot exceed 65,535. A clock above 16,777,216 kHz cannot fit Type VII.

- **Generic display.** An unspecified product type (0) needs 32 free bytes for a new Display Parameters record (`0x21`). (Product types `2`, `3`, `4`, and `6` are also supported for 1.x→2.x conversion.) Choose **Panel scan direction** and **Speakers**. Confirm the first timing’s native pixel dimensions and the displayed red, green, blue and white coordinates against the actual panel. An sRGB flag alone cannot establish the panel’s native colors. Each xy pair must be distinct, both coordinates positive and their sum at most one. If the current values fail those checks, use **Block actions… → Edit base chromaticity** to enter verified panel values before converting. Choose **Review changes** and inspect the result. The new panel declaration can pass file export and still fail the device check.
- **Test equipment.** Product type 1 keeps its designation and needs no panel inputs. **Block actions… → Convert to DisplayID 1.2** converts a matching `0x20` test equipment section back to Type I. Every Type VII clock must be an exact multiple of 10 kHz. Other product types and a general downgrade of a 2.x display are unsupported.

For an edit plan, use `edit_list` with `group` set to `extension`, the physical `block` and `action` set to `to-displayid-2` or `to-displayid-1`. A generic display upgrade also needs `native_pixels` as `[width, height]`, `confirmed_native_rgbw` as the eight exact base EDID CIE 1931 xy values in red, green, blue, white order, and `panel_features` as the scan code 0–7 plus 128 when speakers are **Not integrated**. For example, 128 means left to right, top to bottom, without integrated speakers.

**More… → Reset block** restores the section from the opened document, discarding later edits to that block. To recover an edited section as it was just before conversion, use **More → History → Review and restore** in this tab. History restores a saved copy of the whole document.

If you plan to use the file on Windows too, check the [descriptor selection rules](standards/displayid/README.md). Windows 11 may ignore a converted section that lacks identification, display parameters or the required native timing. Conversion preserves existing information and cannot supply missing panel data.

### Swap or replace an extension

In **Expert → Extensions**, select a data block and choose **Block actions… → Swap with…**. Pick any other data block, including one several positions away. Only these two blocks exchange positions. The editor updates maps and linked references. The CTA with the HDMI extension count override must stay first. Some native and preferred modes can refer only to the first Type VIII or video format block. If a swap would change that target, edit the reference first.

**Block actions… → Replace with empty…** discards the entire selected payload, including its modes, capabilities and settings. Choose CTA, VTB or a DisplayID generation, review what will be lost and check the resulting order. A dependent record elsewhere can prevent replacement. To recover earlier edits, use **More → History → Review and restore** on the saved document.

Two options preserve the list that CRU 1.5.3 shares between the old and new types.

- **Block actions… → Keep detailed timings in VTB** or **Keep detailed timings in CTA** preserves every detailed timing in order. Review the discarded CTA records, descriptors and header settings or VTB standard timings and CVT codes. If the original block contains only detailed timings, use [Convert](#convert-a-timing-only-extension).
- **Block actions… → Keep unparsed records in DisplayID 2.x/1.x** switches the section version and retains every record byte. Timing tags and clock units stay unchanged. Records from the wrong generation require an offline draft until repaired. For a supported timing conversion, use **Block actions… → Convert to DisplayID**.

In an `edit_list` plan, use `group` of `extension` and the physical `block`. For `exchange`, supply the second physical block in `index`. Choose `replace-cta`, `replace-vtb`, `replace-displayid-1` or `replace-displayid-2` for an empty replacement. Set `keep_shared` to `true` to retain the corresponding list. After a type change, **Reset block** restores all 128 original bytes, including the display’s own HDMI address and panel data. The matching `reset` plan uses `restore_local` set to `true` and requires the opened document as `source`. The editor checks that surviving links still reach their targets.

### Convert a timing-only extension

In **Expert → Extensions**, select a CTA revision 3 or VTB-EXT version 1 block. Choose **Block actions… → Convert to VTB** or **Block actions… → Convert to CTA** and review the comparison. The editor keeps the physical block number and every 18-byte detailed timing in order. It updates the block map when present. **More… → Reset block** restores the block from the original document.

Conversion stops if it would discard other descriptors, CTA data or flags, VTB standard or CVT entries, or change native timing assignments or references. A plan uses `edit_list` with `group` set to `extension`, the physical `block` and `action` set to `to-vtb` or `to-cta`. Omit `source`, `source_block` and `index`.

### Convert a TV resolution list

In **Expert → Extensions**, expand the CTA video record and use **Convert to 4:2:0 only** or **Convert to regular TV resolutions**. The entire list changes in place, including in a CTA collection inside DisplayID. Review any updated references and any new color requirements. A reversible encoding change does not prove the display can use the new format.

Expand the resolution count on a video record to add, edit, reorder or remove a single entry in either kind of list. A 4:2:0-only entry can be named in a video preference, but it occupies no position in a 4:2:0 capability map. Removing the last instance of a VIC also removes references that need it. For a reserved code, select the exact row to remove it.

Check the exact CTA video identification code (VIC) when a mode needs 4:2:0 over HDMI. VICs 118 and 120 share a 4K120 timing but have different aspect ratios. Mapping VIC 118 alone leaves VIC 120 without that option. Linux DRM uses the last capability map and only the first 64 regular entries, even for an all-modes map. The editor also checks the 4:2:0-only list. Adding a VIC or moving it past entry 64 can pass file export yet block activation if Linux has no usable way to send that mode.

In an edit plan, use `add_video_mode`, `set_video_mode`, `move_video_mode` or `remove_video_mode` with `y420_only` set to `true` for a 4:2:0-only list. Set `record_index` to the data block's zero-based position and `index` to its local row where applicable. A removal also checks `vic` against the selected row. Set `position` to insert or `new_index` to move. To edit the complete list in one operation, use `set_y420_video_modes`. To start another list, use **CTA controls… → 4:2:0-only TV resolutions** or set `create` to `true` with at least one VIC and no `record_index`. Use **Edit** on the record header to replace the whole list. Inside **Show N resolutions**, each **Edit** changes one entry.

A 4:2:0-only list holds 1–30 entries. For an offline draft, expand **Compatibility / offline draft options** and confirm **Allow repeated codes (offline draft)** for repeats within this list and **Allow unassigned codes in offline draft** for reserved bytes. Plans use `allow_repeats` and `allow_unassigned` independently. Both directions preserve each byte, including different native flags on repeated codes. A code shared with another list still prevents conversion. The editor checks the 4:2:0 map and HDMI links and verifies that a reverse conversion would recover the starting bytes. In a plan, use `edit_list` with `group` set to `video`, `action` set to `to-y420` or `to-video`, the physical `block` and zero-based record `index`. For a collection inside DisplayID, include its `collection_index`.

The video list shows the allowed line counts and calculated rates for CTA video codes with more than one vertical total. The rates use the displayed clock. A single code still occupies one entry. When the source can choose a pixel repetition code in the AVI InfoFrame, the list shows the permitted codes. Add one to the code for the number of transmissions per pixel. An EDID does not record the transmitter's selection.

### Choose established modes

In the base **Established** list, **Edit preset modes…**, **All 11 preset modes** and **Clear all 3 established bytes** write all three bytes. The full set is `2F CF 00` and the empty set is `00 00 00`. **Reset preset modes** filters the original to the same 11 choices. **Restore all 3 bytes** restores the original bytes, including the manufacturer bits. Ordinary **Edit**, **All EDID modes**, **None** and **Reset list** preserve the manufacturer bits. In a plan select `set_established_timings` with `cru_mask` set to `true` to use the CRU mask.

### Work with standard resolutions

In **Expert → Resolutions**, select a standard size or choose **Other** and enter the dimensions. Width is encoded in eight-pixel steps. With a custom height, check that the editor found a supported aspect ratio. The equivalent height uses whole lines. EDID 1.3 and 1.4 support all 20 CRU presets. Earlier revisions encode 1:1 in place of 16:10.

For the base EDID, **Standard (N) → Edit** (with **List… → Edit base 8 only…** / **Edit additional only…**) puts the eight standard positions and the additional six-entry groups in one list. Move rows across group boundaries without moving other descriptors. A change in length fills the base first, then uses existing timing groups and free descriptor slots. An occupied slot or a required first detailed timing reduces capacity. When standard timings remain in a VTB, keep the eight base positions filled.

### Restore or clear a list

Use the list controls in **Resolutions** and **Extensions** to restore an individual entry or a whole list from the original document. A saved extension keeps its original block number through moves and block-map changes. New extensions have no saved source. Use **Reset list** for records that refer to other modes so their references are reviewed together. When other timings have moved, the editor reconnects saved preferences and 4:2:0 capability maps to the surviving modes. A whole CTA reset also updates the shared native timing count and retains Basic Audio when another collection needs it. After a cross-format paste, **Reset block** restores the original CTA revision 1–3, VTB or DisplayID block at the selected extension’s current position. The editor updates the block map and keeps other edits. If exact restoration would redirect a timing reference or discard protected display data, resolve the conflict first or review a reset of the entire extension list. A sublist reset requires the original block type and revision. Check the comparison for changes to preferences, native flags and references. Clearing a dependent list can require removing its references first.

If a timing entry is unreadable, keep the original bytes and inspect the affected slot before replacing the list. Edits in other lists remain available. A VTB extension can also require the base timing list to remain populated. When clearing is unavailable, check the extension and its references first.

For a base EDID with a required preferred timing, **Keep first only** preserves that timing. Use **Delete all as offline draft**, or **Remove as offline draft** for the sole entry, to clear it while preparing a replacement. In a plan, choose `edit_list` with group `detailed`, action `clear` and `allow_empty_base` set to `true`. Resolve dependent references and restore the required timing before checked export or activation.

In **Resolutions → All detailed resolutions**, **List… → Delete all** and **Reset list** affect every Type I or VII timing list in the selected DisplayID section. To work on one list, select it under **DisplayID timing list**. Open **List…** on that record and choose **Delete all** or **Reset from original record**. A reset requires a compatible original at the same position with different contents. After deletion the view returns to **All detailed resolutions**.

For an independent TV or audio list in a physical CTA section, open **Record…** and check the original record number before restoring. **Reinsert original list…** can recover a removed list. For a video list with shared references or an embedded CTA collection, select the parent CTA or DisplayID block in **Extensions** and choose **Block actions… → List… → Reset list** in that block. Check the other records before applying, since this restores all data blocks in the section.

In a VTB, the three lists share 122 bytes. A detailed timing uses 18 bytes, a CVT code uses three and a standard timing uses two. The displayed capacities are alternatives. A reset restores only the chosen list and keeps the other two intact. If the original list no longer fits, free space in the same VTB first. To remove CVT codes deliberately, choose **CVT codes → List… → Delete all** and review the loss of those modes.

[VTB-EXT section 2.6](https://glenwing.github.io/docs/VESA-EEDID-VTB-EXT-A.pdf#page=16) requires all eight base standard positions to be filled before a checked file can use VTB standard timings. To work on the VTB first, choose **Standard → List… → Edit as offline draft…** or **Reset as offline draft**. In a plan, set `allow_partial_base` to `true` on `set_standard_timings` for a VTB or on `edit_list` for its standard timing reset. Fill the base or clear the VTB list before checked export. An unchanged invalid list from the original remains ineligible.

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

### Digital Packet Video Link

For a DPVL 1.0 display, **Inspector** and the extension list show the native panel, packet transport and frame buffer separately. The panel can have different dimensions from the buffer. Neither supplies a selectable raster timing. A delay of 00h means zero, while FFh means that completion takes longer than 1.6 seconds and VESA recommends polling the monitor over USB. See [VESA DPVL 1.0, Tables 3-2 and 5-1 through 5-14](https://archive.org/download/VESAPublicStandards/VESA%20Public%20Standards.zip/VESA%20Public%20Standards/DPVL/DPVLv1.pdf#page=55).

With both scaling widths present, the inspector distinguishes integer-only and variable shrinkage and expansion. The editor preserves the original packet capabilities during unrelated edits. Checked files cannot add or replace these capabilities. Activation requires the original DPVL blocks. An unknown layout remains available for raw inspection and offline drafts.

### DisplayPort compression and color

Look for **DID DisplayPort** in **Inspector**. An external DisplayPort receiver and an embedded panel have different stream and overlap rules. For Type VII Display Stream Compression (DSC) pass-through, keep the VESA organization block that supplies the target rate. A zero integer part leaves the rate unresolved. The [DisplayPort checks](standards/displayport/README.md) show how the flags and fractions are stored. An EDID file cannot establish the current physical link rate.

Checked export and activation can retain an existing DSC warning when you make an unrelated edit. Keep the affected record unchanged. Both checks reject edits that introduce missing or conflicting pass-through targets. If the integer is zero and the fraction is nonzero, adding, changing or duplicating that record requires an offline draft. You can export a file with a repaired target. To activate that repair, the original display data must already advertise the target rate and pass-through for that timing.

The EDID sRGB flag requires the [standard primaries and white point](standards/color/README.md). EDID Wizard uses 2.20 as an approximation for the gamma field of a new sRGB declaration. The full transfer curve is piecewise. A file can retain a different original value, including the 2.50 example in [E-EDID A1 §6.1](https://glenwing.github.io/docs/VESA-EEDID-A1.pdf#page=25). A new EDID 1.4 gamma reference (FFh) needs transfer data. Changing the index or coordinates of an additional white point creates a new reference when its gamma is FFh. For DisplayID 0Eh, inspect each listed transfer record. A declared response needs at least one stored value. A single implicit endpoint cannot supply the curve.

A DisplayID interface combination can name a custom color space (upper digit 7) or custom transfer function (lower digit A). [DisplayID 2.1a Table 4-30](standards/color/README.md) requires a separate definition. The editor can preserve these codes. It cannot verify a newly selected definition, so choose **Save an offline draft** for new custom combinations.

### HDMI Forum versions

EDID Wizard uses only version 1 of the HDMI Forum vendor-specific data block (HF-VSDB) or sink capability data block (HF-SCDB) to determine link limits or edit individual fields. You can inspect other versions and preserve their bytes. If either the original or the candidate contains an unsupported version, checked export and activation are blocked, even for an unrelated change. Choose **Save an offline draft** or use `--draft` to keep the edit.

The [HDMI checks](standards/hdmi/README.md) cover the six original fixed link rates, blanking, audio and compressed line size. A timing above the simple clock estimate needs an exact match to the original timing and sampling format. With a maximum above 48 Gbit/s, the editor still needs a route within the six modeled rates to qualify a new signal. Validation derives the audio packet load from the EDID's declared CTA/embedded audio blocks via `audio_stream_for_edid()` (zero for audio-less sinks), while standalone helper defaults remain 32-channel PCM at 48 kHz. The display file cannot reveal the actual audio load or negotiated rate.

The HDMI compatibility profile pairs codes for four UHD modes. HDMI VICs 1, 2, 3 and 4 correspond to CTA VICs 95, 94, 93 and 98 in that order. The editor reports missing partners in physical HDMI declarations. The EDID alone cannot establish the HDMI edition. Adding a legacy HDMI code still requires a matching regular CTA video entry.

The [editor’s HDMI profile](standards/hdmi/README.md) favors CTA Type VII over DisplayID Type I and CTA Type VIII over the DisplayID VESA timing bitmap. The review flags coexisting alternatives and identifies whole sections whose signals fit 18-byte descriptors. Check the available slots and timing preferences before moving any entry.

### CTA records and display limits

If a CTA record fails to decode, **Quick fix** and **Expert** identify its block and byte offset. Before limiting refresh rate, VRR or color depth, inspect the record in **Expert → Extensions**. Use **Record… → Edit hex bytes** to repair it or **Record… → Remove** to drop it. Review the changes before applying them.

The editor hides field controls for AMD FreeSync versions above 3, Dolby audio versions other than 1 and unrecognized Dolby Vision layouts. For Dolby Vision versions 0 and 2, you can edit the target luminance PQ codes. Version 1 stores luminance directly. A complete replacement payload starts with `46 D0 00` and determines which fields appear.

In **Quick fix → Color depth & RGB** (**Limit maximum color depth** mode), select **Remove Dolby Vision from this EDID** for limits below 12 bits per component. If the editor cannot verify the Dolby Vision profile, every depth limit requires explicit removal.

### HDMI latency

In **Expert → Extensions**, open the HDMI record’s **Edit** modal (latency menus use **Absent**, **Unknown (0)**, **Unsupported (255)**, and **Value (ms)**) or **Edit section… → HDMI latency** dialog. In the latter's support menu, choose **Unknown latency** to clear a time or **No** to mark the signal unsupported. Leave that time blank for either choice.

In a `set_hdmi_latency` plan step, use `"unknown": ["video", "interlaced_audio"]` in `params` to mark those two times unknown. You can also set `"audio_ms": 0` for no audio delay and `"interlaced_video_supported": false` for unsupported interlaced video. These four values encode as `00 01 FF 00`. Omit the time and support flag for each channel listed in `unknown`.

### HDMI audio

The audio record menu shows the codec, channels, rates and sample sizes when defined. Use these details to choose the right original record, especially when several share a codec. For ordinary LPCM, Linux DRM passes at most 15 short audio descriptors and the last speaker mask it reads to the audio driver. The [ASoC checks](standards/audio/README.md) model a particular Linux channel selector. Check the receiver output before relying on every advertised channel.

In **Expert → Extensions → CTA controls → HDMI audio**, set the stream count and leave the descriptor list empty for multistream audio. New blocks use the [short form with a stream-control byte](standards/audio/README.md). Edits retain the count byte in older blocks. In a plan, omit `descriptors` from `set_hdmi_audio` to preserve existing rows or send `[]` to remove them.

For [legacy HDMI 3D audio](https://www.astrodesign.co.jp/english/astro/Update/model/VA-1845/Manual_Ver1_00_UtilitySoft.pdf#page=152), select LPCM or One Bit Audio, 9–32 channels, sample rates and a shared speaker layout. LPCM uses sample sizes. One Bit Audio uses a format-specific byte. The editor checks every row against the common layout. An unchanged record retains any hidden bits in the header, descriptors and layout. To edit a record with such bits, first review and repair the complete record in **Record… → Edit hex bytes**. It uses the transmission limits of 12, 24 or 32 channels for layout 1, 2 or 3 respectively. The check applies only to the [legacy HDMI 3D descriptor form](standards/audio/README.md). It cannot establish which speakers are connected.

In **CTA controls… → Add audio format**, choose the format and any extension first. Under **Compatibility defaults**, choose **Use compatibility defaults** to fill the visible fields for that codec. Review channels, rates and profiles against your receiver before applying. The button is unavailable for DRA, which has no named preset in CRU 1.5.3. Existing descriptors and saved plans keep their values.

In **Add audio format**, changing **Format** or **Format Code Extension** clears **Format flags**, rebuilds **Audio features**, and drops unsupported sample rates rather than restoring them if you switch back. Choose at least one sample rate.

For [MPEG-H audio](standards/audio/README.md), activation requires one original descriptor to cover the selected rates, profiles and level together. If it advertises both profiles, you can keep either one. You can lower a maximum within levels 1–5. Level 0 means unspecified and matches only 0.

For HDMI audio, a legacy HDMI vendor record also counts when it appears inside DisplayID. More than two channels of One Bit Audio need speaker positions in the first Speaker Allocation Data Block. Activation checks these positions in both file order and Linux order, where physical CTA extensions come first.

For CTA LPCM 3D, use **Add audio format** with format 15 and extension 13 (1–32 channels). On HDMI, include **Room configuration** even for two channels. Above two channels, both regular LPCM and LPCM 3D require speaker positions in the first Speaker Allocation Data Block. A later block cannot supply missing positions.

When no Speaker Allocation Data Block exists, **Add speaker allocation** lets you add it in the same review as six or eight channels of LPCM. Choose the actual layout of the receiver. The new record needs four bytes in the selected collection. In an `add_audio_format` or `set_audio_format` plan, set `speaker_layout` to `5.1` or `legacy-5.1` for six channels, or `7.1` or `legacy-7.1` for eight. Use **Speaker setup** separately to edit existing positions or define another layout.

When a Linux ASoC HDMI route uses the selected speaker block's first byte for ELD, the extended positions in the CTA-861.7 **5.1** and **7.1** presets can be lost. The **Legacy** presets correspond to CRU’s masks. Check the active mask again after removing a speaker block. An earlier mask that omits the front pair can then cause stereo requests to fail on this route. A contradictory NonMixed flag can coexist with readable HDMI rows. Correct the stream count or clear the flag before delivery.

In **Speaker setup**, **5.1 / 7.1 (Linux/CTA-861-J)** sit at the top level, while **5.1 / 7.1 (Annex V)** and **Legacy 5.1 / 7.1** sit inside **Legacy / Annex V presets & reserved bits**. Presets keep bits 20–23 by default. With `FF FF AF`, **Legacy 7.1** produces `4F 00 A0`. Check **Clear unused reserved speaker bits (20–23)** for `4F 00 00`. In a `set_speaker_allocation` plan, use `layout` set to `legacy-7.1` and `clear_reserved_bits` set to `true`. **Clear all** discards both selections.

In **Room configuration**, you can keep or clear reserved speaker mask bits 19–23 already present in the record. You cannot add new ones. In **Speaker locations**, moving an unchanged row keeps its original bits. If a row has a reserved speaker ID, choose a defined ID before changing or duplicating it. ID 31 requires coordinates. If two inactive rows look identical but have different reserved bits, deleting just one can be ambiguous. Use **Record… → Edit hex bytes** to select the intended bytes and verify the change.

The room speaker mask and the active speaker locations can describe different layouts. For 3D LPCM, provide enough channels for the larger layout. A display might advertise nine active locations and a 9.1.6 mask, requiring 16 channels. The [audio evidence](standards/audio/README.md) identifies the layout and the edition used to interpret it.

### Video capability and HDR metadata

On a new **Video capability** record, **Use standard video capability defaults** switches on both quantization flags and leaves all three scan choices at zero. Review the flags against the display. Existing records keep their values when reopened.

For **Static HDR metadata**, changing only the flags keeps all optional luminance bytes. Select **Clear all optional luminance fields** to remove those bytes. A zero code occupies space and has a different representation from an absent field.

### Manual codes in CRU files

For a compressed HDMI link, open **HDMI Forum → Edit section… → Maximum DSC chunk**. Under **Compatibility / chunk code input**, set **DSC chunk input** to **Chunk code (1–63)**. Code 5 means 6 KiB. A blank code clears the six-bit value. This input uses CRU packing. If a DSC flag, rate or slice selector is set, the editor completes the three-byte group so CRU 1.5.3 reads it. With DSC on, a stored zero means 1 KiB. To leave a missing byte absent, use **Size (KiB)** and enter `0`.

To use the same packing in **HDMI Forum features**, **VRR range** or the DSC dialogs, open **Compatibility / offline draft options** and select **Compact trailing optional HDMI Forum fields** (checkbox in composite **Edit**, `<select>` in **Edit section…**). In a plan set `cru_packing` to `true`. This also reclaims space from empty trailing groups. Unknown trailing bytes stay in place. Verify that a newly completed DSC group describes the correct capacity before exporting.

In **Expert → Extensions**, expand a CTA video list and choose **Add TV resolution** or **Edit**. For a separate list, choose **CTA controls… → Add video mode → Destination list → New list**. Under **Compatibility / numeric byte input**, set **TV resolution input** to **Numeric SVD byte (legacy)** and enter 0–255. Bytes 129–192 encode native VICs 1–64. For example, `129` selects VIC 1 with **Native resolution** set to **Yes**, and `193` selects VIC 193.

Codes 0, 128 and 220–255 require an offline draft. In `add_video_mode`, `set_video_mode` or `set_y420_video_modes` plans, set `allow_unassigned` to `true` for these codes. Replace or remove them before checked export.

To repeat a TV resolution, open **Compatibility / offline draft options**, select **Allow repeated codes (offline draft)**, or set `allow_repeats` to `true` in the plan. Each occurrence keeps its own position in the list. Use the individual rows for repeated 4:2:0-only codes with different native flags. A code cannot appear in both the ordinary and 4:2:0-only lists. Adding repeats within one list requires an offline draft. Checked export can preserve inherited repeats or remove them.

In **Expert → Extensions**, open the HDMI record and choose **Edit section… → HDMI resolutions** (not present in composite **Edit**; the comma-separated **Video codes** input sits inside collapsed **Edit numeric code list / offline draft**). Use **Add HDMI resolution** to add a code, change it in its row, move it with the arrows or choose **Remove**. You can also edit **Video codes** as a comma-separated list. The record holds at most seven codes if space permits. HDMI codes 1, 2, 3 and 4 require CTA modes 95, 94, 93 and 98 respectively. Unassigned codes require **Allow unassigned codes in offline draft** for each edit. For repeated HDMI codes, separately open **Compatibility / offline draft options** and select **Allow repeated codes (offline draft)** or set `allow_repeats` to `true` in `set_hdmi_vics`. Both cases require an offline draft.

Choose **Add missing TV resolutions → Yes** to append the regular TV modes required by the HDMI list in the same review. A `set_hdmi_vics` plan can set `add_missing_tv` to `true`. The editor checks all collections first and adds each missing mode once, in HDMI list order. Existing modes stay in place. A 4:2:0-only conflict or insufficient space stops the edit. Review the resulting TV list and the display’s link limits before using it.

To reclaim space in the legacy HDMI record, select **Compact trailing empty HDMI fields** (in composite **Edit**) or **Pack optional HDMI fields for CRU → Yes** (in **Edit section…**) when editing its address, clock, deep color, content types, latency, resolutions or 3D layout. A plan can set `cru_packing` to `true`. This drops empty trailing fields, including an empty final video header. It keeps the physical address, any remaining latency pairs, image size, 3D information, reserved bits and unknown trailing bytes.

Use **HDMI resolutions… → Delete all** or **Reset list** to change just the HDMI codes and keep the current physical address. If the original list contains duplicate or unassigned codes, **Reset as offline draft** restores those codes separately. This needs one identifiable HDMI record in the original and current block. If the original and current DisplayID sections each have just one embedded CTA collection, Reset can follow that collection after other records move. For multiple collections the position must still match. A reset requires every assigned code’s matching CTA mode.

After removing duplicate or unassigned HDMI codes from an imported file, you can export the corrected file if it passes the other checks. A display test or installation still requires a valid original display read.

To enter an unsupported audio descriptor, expand its CTA list and choose **Add other format…** or **Edit other format…**. To start a list, choose **CTA controls… → New list with other audio format**. This also works inside DisplayID. Choose **Audio input** and enter the values in decimal.

| Input | Values |
|---|---|
| Three decimal bytes | Three values from 0–255 without a block header |
| Other (0) | 1–32 channels, sample rates and flags 0–255 |
| Extension | Extension number 0–31, 1–32 channels, sample rates and flags 0–7 |

For example, extension 31 with 28 channels, 48 kHz alone and flags 5 gives `FB 84 FD`. The editor labels this count **28 ch (CRU)**. It describes the generic CRU fields and does not establish a decoder limit. Use **Choose codec…** to replace an unsupported entry in its current position. Enter the channel count for the chosen codec if it has one. You can keep, move or remove an inherited unsupported descriptor. Adding, changing or duplicating one blocks checked export and device use. Review the bytes and choose **Keep as offline draft**.

For assigned extensions such as DRA (7), **Edit** uses the codec’s fields. For CRU’s generic layout, select **More… → Edit CRU audio fields… → Extension** or choose **Extension** while adding another format. Set **Use legacy byte encoding for this assigned extension → Yes**. Each change of number clears that choice. The channel bits can encode a level or be reserved for that codec. Check the decoded result. The same export and device checks apply to both editors.

For a new **Colorimetry** record, **Use standard defaults (xvYCC + MD0)** selects xvYCC601, xvYCC709 and MD0 (`E3 05 03 01`). It clears pending choices, including permission to set reserved bits. Existing MD1–MD3 bits can be kept or cleared. To set one, open **Reserved metadata bits (offline draft only)** and check **Allow reserved metadata bits in offline draft** before selecting the bit. Clear new reserved bits before checked export or device use.

To edit a complete record, choose **Record… → Edit hex bytes**. Include the CTA header. For example, `41ff` describes one video byte with an unassigned code. Keep it in an offline draft.

## Ordered edit plans

A plan is a UTF-8 JSON array. In the browser, open **Expert → Resolutions → Import / Copy / Plan… → Open plan**, select a JSON file or paste the array, then review the combined changes. Use **Back** or **Cancel** to leave the browser copy unchanged. The same plan works on the command line. Each operation sees the result of the previous operation. Failure identifies the step and prevents file output. Use `--plan -` for standard input. Keep individual modifier flags separate from a plan. A plan may contain up to 512 operations and 1 MiB of JSON.

- `type` names an operation. `params` contains its named parameters. Use JSON numbers and booleans. Supply byte fields as hexadecimal strings. In the catalog, `keys` lists the columns of a timing, audio or video row in order. The manual timing object lists types under `fields`. Supply numeric rates, boolean sync polarities and whole pixels or lines for geometry.
- Base EDID is physical block 0. A top-level `extension` selects physical block 1 or higher, counting block maps. Specify the block when several matching sections exist. For a base timing, omit `extension`.
- `record_index` is the zero-based position among all records in the selected collection. A typed CTA operation can use `extension` plus `collection` to select the zero-based DisplayID record containing an embedded CTA collection.
- Document operations such as `move_extension` and `edit_record` take their physical block in `params.index`. For `edit_record`, use `position` for a record and `collection_index` for an optional embedded CTA collection. Use `action` values `add`, `replace`, `move`, `copy` or `remove`. When adding or replacing a complete embedded CTA collection, encode its own references for the resulting order. References in existing collections follow their surviving targets. Read the current layout again after changing block order or maps.

### Choose a DisplayID detailed timing list

In **Expert → Extensions**, use **Resolutions** on the Type I or Type VII record you want. The **DisplayID timing list** selector switches between individual records and the combined view. **+ Add** inserts into the selected list. To start a separate list, choose **DisplayID controls** and the new resolution list option. The first timing and its three-byte record header are added together. A new Type I list can use **Type I list revision → Revision 1 (legacy compatibility)**. For this layout in a plan, set `create` and `cru_type_i` to `true` on `program_timing` or `add_displayid_timing`. An existing record keeps its revision. Check the encoded timing and review the changes before applying.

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

A refresh cap also filters [18-byte descriptors in CTA extensions](https://www.scribd.com/document/800341552/ANSI-CTA-861-I-Errata-Updated) (Annex A.2.11.1). It removes excessive rates from Established Timings III (`0xF7`), three-byte CVT (`0xF8`) and additional standard timings (`0xFA`). Ordinary and reduced-blanking 60 Hz choices are checked separately. Empty lists disappear and unused space at the end is zero-filled. Other descriptors stay intact. Only detailed timings count toward native timing counts and detailed timing references.

On DisplayPort and eDP, Linux may derive its variable refresh interval from an EDID 1.4 continuous frequency flag and a range-only descriptor. The same descriptor also limits fixed rates. When narrowing the interval would exclude a retained fixed mode, apply the refresh cap first and then set the narrower interval. Turning variable refresh off clears the flag for that descriptor. This can stop Linux from inferring additional modes. Inspect the resulting mode list before keeping a trial.

New Adaptive-Sync descriptors use the six-byte layout from [DisplayID 2.1a Table 4-51](standards/displayid/README.md). You can edit known fields in a longer descriptor, reorder entries and remove them. The editor preserves the unknown bytes. It cannot add a new entry to a longer layout. Adding or changing unknown bytes in imported data requires an offline draft. Removing them from a retained six-byte range also requires a draft.

A DisplayID Adaptive-Sync descriptor can use zero as its encoded minimum. To turn VRR off in a plan, set both bounds of the VRR goal to zero. A new or changed Adaptive-Sync maximum needs an advertised CVT reduced blanking v3 timing at that nominal rate. An exact refresh cap can remove the matching timing if its actual clock puts it above the ceiling. The editor then checks for a lower matching maximum and removes a descriptor that no longer has one. Check the remaining ranges in the preview.

**Calculated rates** in the inspector use [DisplayID 2.1a Table 4-52](standards/displayid/README.md#adaptive-sync). For example, an encoded 48–120 Hz range at 3840 × 2160 can give a 47.925 Hz minimum on a 60 Hz RB3 base and 47.931 Hz on a 120 Hz base. The 60 Hz base still caps operation at 60 Hz. The descriptor’s 120.078 Hz upper tolerance applies to the 120 Hz base. A zero minimum leaves the lower limit undefined.

The readout shows up to six matching RB3 timings, with the maximum rate first. It keeps the encoded values visible and skips the calculation if there are multiple Adaptive-Sync blocks or no RB3 match at the maximum. Actual playback depends on the source, link and display.

With HDMI Forum VRR enabled, the editor interprets a zero maximum relative to the active timing. Its compatibility checks use progressive timings at 50 Hz or above. A new fixed maximum must be achievable with the advertised timings and link. Fast Vactive can extend that fixed limit when the display also declares negative MVRR support. Linux activation also checks the rates DRM derives from the listed timings and the modes it infers from frequency ranges. Switching to zero fails activation if either set of rates would widen the original range. Neither supplies evidence for a higher fixed maximum.

For example, a 2560 × 1440 DisplayID Type X standard CVT timing at nominal 100 Hz can yield 99.974 Hz in the file and 100.012 Hz in Linux. If a 110 Hz cap removes the only timing supporting a fixed 100 Hz VRR maximum, switching to zero would let Linux exceed the old maximum. The cap disables HDMI VRR in that case. It can retain a mode-dependent range when both the listed and Linux rates fit.

[AMD FreeSync over HDMI](standards/vendor/README.md#freesync-limits) has its own minimum and maximum. Narrowing a version 3 range preserves a lower legacy maximum and refuses a new minimum above that fallback. A changed FreeSync interval of 10 Hz or less triggers an advisory about the reviewed amdgpu driver. The HDMI Forum setting is independent. When editing **FreeSync range** from the record or **CTA controls…**, **Enabled → Leave unchanged** keeps a disabled record off. In a `set_freesync_range` plan step, specify `"enabled": false` to keep it off.

An enabled FreeSync record above version 3 or longer than 21 payload bytes disables the refresh and VRR limits in **Quick fix** and **Expert**. The length includes the three-byte vendor ID and excludes the CTA header. Linux DRM ignores longer records. You can still edit the range in a longer version 1–3 record under **Expert → Extensions**. The length alone does not block color depth limits.

An exact VRR request checks the maximum even when the file already lists that value. For HDMI, a new fixed maximum cannot exceed the achievable rate, while unchanged nominal maxima, mode-dependent `vrr_max=0` ceilings, and sub-100 Hz mode-relative requests allow half-up nominal rounding (±0.5 Hz). For DisplayID Adaptive-Sync the corresponding nominal CVT-RB3 timing must exist. A refresh cap can preserve an existing nominal HDMI value such as 144 Hz for 143.988 Hz if support has not fallen. It cannot keep a stale 143 Hz maximum when the fastest eligible timing is only 120 Hz.

An exact HDMI maximum below 100 Hz has to follow the active video mode. For example, a 60 Hz request is unsuitable if Linux can also select a faster eligible mode. Limit the available timings first or choose a supported range. DisplayPort continuous ranges must still contain any fixed modes the driver can use, including fractional companion rates. A 59.94 Hz mode lies below a requested 60 Hz minimum.

A refresh cap can lower the HDMI VRR maximum further than the requested ceiling. On the LG sample, a 143 Hz cap removes the three timings near 144 Hz. The fastest remaining timing supports 120 Hz, so the HDMI VRR maximum falls to 120 Hz. The separate FreeSync and base EDID limits become 143 Hz. An exact VRR request fails if the display data cannot support it. See the [HDMI checks](standards/hdmi/README.md).

### Timing methods and units

`program_timing` targets `auto`, `base`, `cta`, `vtb` or `displayid` (and supports `"method": "auto"`; `--add-resolution` defaults to both while plans omitting them default to `base`/`cvt-rb2`). Set `replace_index` to replace an existing detailed timing, or `position` to insert one. The interactive editor shows the encoded totals, porches, sync widths, pixel clock and resulting rate before commit.

- **Automatic PC**, **Automatic HDTV** and **Automatic CRT** choose a matching reference mode at the requested rate. When no reference fits, PC and HDTV use CVT-RB and CRT uses CVT. **Native PC** and **Native HDTV** keep the normal-rate geometry while changing the clock.
- **Exact** and **Exact reduced** keep the original sync polarities when replacing a timing with separate sync. Override them with `"polarity": [true, false]` for positive horizontal and negative vertical sync. **Exact CRT** derives its pulse widths and polarities from CVT.
- The four methods ending in `-standard` preserve the entered width and target the requested refresh, following [CRU’s timing options](https://www.monitortests.com/forum/Thread-Custom-Resolution-Utility-CRU). For the rounding rules in [VESA CVT 1.2](https://glenwing.github.io/docs/VESA-CVT-1.2.pdf) and [GTF 1.1](https://glenwing.github.io/docs/VESA-GTF-1.1.pdf), choose `cvt`, `cvt-rb`, `cvt-rb2` or `gtf`. Check the resulting width as well as the rate. Direct interlaced `cvt-rb2` is a [legacy compatibility calculation](standards/timing/README.md). A request for 60 fields per second produces 30 frames per second. CVT 2.0 and 2.1 specify progressive scan for RB2 and RB3.
- With **VESA GTF**, choose one input under **Calculate from**. In a plan, supply one of `refresh_hz` (field rate), `h_rate_khz` (line rate) or `pixel_clock_khz`. An explicit clock must fit the destination clock step. If the hardware cannot generate the ideal clock, [VESA’s GTF Appendix A, p.30](https://vesa.app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/file/769079003152) recommends running the calculator again with the nearest achievable pixel clock as the sole input. Check the resulting rate. GTF rounds a calculated clock once, directly to 10 kHz for a detailed descriptor or DisplayID Type I and to 1 kHz for Type VII.
- In a base EDID 1.4 descriptor, `"margins": true` calculates 1.8% borders with `gtf`, `cvt` or `cvt-rb`. Do not combine calculated margins with explicit borders. Direct GTF, CVT and CVT-RB v1 clear inherited borders on base 1.4 replacements unless you supply them explicitly. Direct CVT-RB2 clears both borders and requires zero if you specify them. Manual edits can keep them. Neither RB2 nor RB3 has a margins option. [E-EDID A2 §3.12](https://glenwing.github.io/docs/VESA-EEDID-A2.pdf#page=51) puts the borders outside both the addressable image and blanking. [EDID 1.3](https://glenwing.github.io/docs/VESA-EEDID-A1.pdf#page=23) uses the earlier counting rule. The editor shows the EDID 1.4 totals alongside the CRU and Linux counts when they differ.
- Native DisplayID Type X with `cvt-rb2` accepts `min_vblank_us` of 460 or 300. The shorter interval requires interface support. CTA Type X RB2 uses 460 µs. For either RB2 or RB3 with an alternate minimum, activation requires a matching signal in the original display data. The editor reports when calculated blanking falls short of the request.
- DisplayID Type X can specify CVT reduced blanking version 3. With standard blanking intervals, 1920 × 1080 at 60 Hz requires 133.367 MHz. The extra 350 parts per million and rounding up to the next kHz put the delivered rate slightly above 60 Hz. An exact 60 Hz limit excludes this timing. See the [timing examples](standards/timing/README.md).
- Pixel clocks are in kHz in plans and **Inspector**. Base, CTA and VTB detailed descriptors use 10 kHz increments up to 655,350 kHz. DisplayID Type I also uses 10 kHz increments, up to 167,772,160 kHz. Type VII uses 1 kHz increments up to 16,777,216 kHz. These are encoding limits. Check the display’s actual limits and the resulting rate after the timing generator rounds a request.
- DisplayID SDR brightness is separate from the panel’s native luminance and CTA HDR values. A field marked **unspecified** supplies no evidence for a new claim. Check the [SDR brightness example](standards/displayid/README.md#native-luminance-and-sdr-brightness) before changing a range.
- Stereo declarations are specific to a signal. Native DisplayID stereo timings need a matching generation of the stereo interface record. A display range alone cannot authorize a new stereo format for activation. See [stereo and tiled displays](standards/displayid/README.md#stereo-and-tiled-displays).
- **DisplayID product** and the standard **DisplayID fields** in **Tiled display layout** accept decimal product codes or `0x` followed by one to four hexadecimal digits. For CRU’s hexadecimal `1234`, enter `0x1234` or `4660`. See [CRU tile entry](#cru-tile-entry) for the four-digit format and one-based locations.
- Removing a tile record or reordering DisplayID sections can change [which tile Linux sees](standards/linux/README.md#which-tile-linux-sees). While any tile remains, activation requires the same selected layout and identifier and the same combined single-monitor flag. Removing an earlier tile can change that flag even when the final record is unchanged. You can still export a valid file. Removing every tile does not trigger this check.
- For an interlaced preset, specify full-frame dimensions and the field rate. Review both field and frame information. A strict refresh limit uses actual signal rates and their applicable alternates. For example, 60.32 Hz exceeds a 60 Hz cap even if a menu rounds it to 60. Linux can also generate a slightly faster alternate. The alternate for VICs 6 and 7 is about 60.002 Hz, so an exact 60 Hz limit removes those entries.
- The legacy HDMI TMDS clock uses 5 MHz steps through 340 MHz. Zero leaves the clock unspecified. Deep Color and dual-link DVI require an explicit legacy clock. The Forum maximum character rate covers rates above 340 MHz, in 5 MHz steps through 600 MHz. Zero leaves the legacy limit in effect. A Forum limit of 600 MHz cannot by itself authorize 297 MHz if the legacy limit is 225 MHz. Higher TMDS rates require SCDC.
- When adding an HDMI or HDMI Forum record, **Use compatibility defaults → Yes** sets 340 MHz for HDMI or 600 MHz with SCDC for HDMI Forum. In `add_hdmi_support` and `add_hdmi_forum` plans, use `cru_defaults` set to `true`. Both clocks are unspecified by default. For an existing record, **Standard max (340 MHz)** / **Standard max (600 MHz)** (or **340 MHz** / **600 MHz** / **Clear (0)** in composite **Edit**) fills only the clock or rate. **Clear maximum** enters zero. Review the SCDC setting separately.
- To reproduce a nonstandard HDMI clock offline, open **Expert → Extensions** and choose **Edit section…** on the HDMI or HDMI Forum record. Choose **HDMI TMDS clock** or **Max TMDS character rate**. Set **Allow unassigned codes in offline draft** to **Yes** to enter any byte value as 0–1275 MHz in 5 MHz steps. In a plan, set `allow_unassigned` to `true` on `set_hdmi_tmds_clock` or `set_max_tmds_character_rate` and save with `--draft`. The choice resets when you reopen the dialog. Checked export and display tests still enforce the original limits.
- The HDMI 2.1 Fixed Rate Link (FRL) and DSC FRL fields use codes 0–9. Zero disables the corresponding link mode. Codes 1–6 indicate 9, 18, 24, 32, 40 and 48 Gbit/s. [HDMI 2.2](https://www.hdmi.org/spec/hdmi2) adds 64, 80 and 96 Gbit/s. [Linux DRM](https://kernel.googlesource.com/pub/scm/linux/kernel/git/torvalds/linux/%2B/141b164bbe186423e295b139e40e8e2d11cf1341/drivers/gpu/drm/drm_edid.c#6170) maps codes 7, 8 and 9 in both fields to four lanes at 16, 20 and 24 Gbit/s each. Keep each at or below the original value and DSC FRL at or below FRL. The editor reads all three higher rates. Its video and audio line calculations cover only codes 1–6. The GPU, driver, cable and display must all support the actual link. If a new timing requires a rate beyond the verified calculations, a high selector alone cannot authorize it. When the VRR maximum follows the active mode, a retained high-rate mode still counts as a possible increase in the refresh ceiling.
- When enabling HDMI DSC 1.2, choose nonzero values for both FRL rates and a slice selector from 1 to 7. Use selector 3 or higher for a display with DSC and either 8K50A or 8K60A. The [8K check](standards/hdmi/README.md) distinguishes these 10-bit 4:2:0 formats from modes with a different aspect ratio. Below selector 3, 0.6.0 emits a non-blocking profile warning, while new DSC-off inconsistencies are still rejected. An unrelated edit can retain an inherited issue.
- To turn off compression, open the HDMI Forum record and either uncheck **Enable DSC 1.2a** in composite **Edit** (disables DSC controls and asks to confirm clearing unless **Keep DSC format and transport fields when disabling DSC** is checked) or choose **Edit section… → Display stream compression 1.2** and set **Enabled** to **No**. By default this clears the DSC format flags, DSC FRL rate, slice selector and chunk code. The main FRL rate and Quick Media Switching (QMS) flags stay unchanged. The same applies to `--dsc off` and **HDMI Forum features → DSC 1.2 → No**.
- To change DSC support independently in either HDMI Forum dialog, select **Keep DSC format and transport fields when disabling DSC**. In `set_dsc_1p2` or `set_hdmi_forum_features` plans, use `keep_dsc_fields` set to `true`. If disabling support leaves active DSC fields, keep the result as an offline draft until you clear those fields or restore support.
- DSC slice selections use catalog codes. `set_dsc_max_chunk_bytes` takes `chunk_kb` from 1 through 64 KiB for the total compressed line. The six-bit code stores the size minus one. An input of 0 resets the code without adding a missing field. **Inspector** and the initial field value reflect the stored state (code `0` means `1 KiB` when DSC is enabled); the composite **Edit** modal does not live-toggle `0 KiB` ↔ `1 KiB`. A missing byte stays blank. The toggle preserves a size you entered manually.
- HDMI VRR uses a 1–48 Hz minimum and an explicit 100–1023 Hz maximum, or a zero maximum that follows the video modes. By default two zeros clear the range, Cinema VRR, Negative MVRR, Quick Media Switching (QMS) and both QMS target frame rate flags. M Delta and Fast Vactive stay unchanged. AMD FreeSync uses a separate encoding.
- To clear just the two limits, open **Edit section… → VRR range**, enter `0` in both fields and select **Keep VRR feature flags when clearing the range**. In a `set_vrr_range` plan, use `range_only` set to `true`. Check **HDMI Forum features** before export. Retained features may still allow variable refresh or require an offline draft.
- In **Quick fix → HDR & colorimetry** and **Expert → Extensions**, a minimum luminance in cd/m² must be positive and at most 1% of the encoded peak. Entering 50 cd/m² for the peak stores code 1, about 51.095 cd/m². A minimum of 0.51 fits. A minimum of 0.511 exceeds the limit. This applies whether you edit the two values together or separately.

For example, this plan replaces the first base timing in an EDID 1.4 file. GTF at a 60 kHz horizontal rate produces a 158.4 MHz pixel clock with 32 pixels on each side and 19 lines on each edge. The EDID 1.4 totals are 2640 × 1152 at 52.0833 Hz. Linux and CRU use 2576 × 1114 at 55.1981 Hz for the same bytes. Check both against the original panel limits before accepting the edit.

```json
[
  {
    "type": "program_timing",
    "params": {
      "target": "base", "replace_index": 0, "method": "gtf",
      "width": 1920, "height": 1080, "h_rate_khz": 60, "margins": true
    }
  }
]
```

### CRU tile entry

In **Expert → Extensions**, open the DisplayID section and choose **DisplayID controls… → Tiled display layout**. Under **Compatibility layout options**, the **Tile editor** menu switches between two ways to enter a revision 0 record. Review the selected form before saving.

| Field | DisplayID fields | Legacy compatibility fields |
|---|---|---|
| Right tile of a 2 × 1 grid | Column 1, row 0 | Column 2, row 1 |
| Vendor ID in DisplayID 1.x | Three uppercase letters such as `ABC` | Three letters or six hexadecimal digits such as `414243` |
| Vendor ID in DisplayID 2.x | `AA-BB-CC` | `AABBCC` |
| Product ID for decimal 4660 | `4660` or `0x1234` | `1234` |
| Serial number | 0–4294967295 in 1.x, 1–4294967295 in 2.x | 1–4294967295 or blank to encode zero |

In CRU mode a new record defaults to **Single** under **Physical enclosures** and **Display at tile location** for both behaviors. Single-tile behavior also offers scaling and cloning. CRU mode converts unknown behavior codes to **Other** on save. For a plan, set `cru_layout` to `true` in `set_displayid_tiled_topology`. Use one-based locations, integer `product_code` values such as `4660` and `serial_number` set to `0` for blank.

Each grid dimension is 1–64 tiles. Enter the size of one tile, 1–65536 pixels per axis. Each bezel value and the pixel multiplier range from 0 to 255. Multiply the value by the multiplier and divide by ten for pixels. For example, a value of 4 and a multiplier of 5 mean 2 pixels.

For checked export, use a positive multiplier for nonzero bezels. Even with zero bezels, DisplayID 1.3 requires it for **multiple enclosures** and DisplayID 2.x requires it for **a single enclosure**. In a two-tile grid the partial-tile behavior bits are ignored. Check them again if you resize the grid.

A blank CRU serial is valid in 1.x. Keep it as a draft in 2.x. Use a draft for a legacy vendor ID that does not decode to three uppercase letters or a position outside the grid. Linux groups tiles by the vendor, product and serial bytes. Changing that identifier can join unrelated displays, so activation blocks a changed tile even when it passes checked export.

For a repeated tile, choose **Edit** on its own row. Other records keep their bytes. CRU reads the first 22 payload bytes of a tile from the matching DisplayID generation. If the header changes or extra bytes would be lost, compare the displayed header and trailing bytes, then select **Replace the tile header and discard any trailing bytes**. Choose **Review changes** and **Keep as offline draft**. Repeated tiles and conversions from unsupported headers or oversized records stay offline. A shorter payload cannot supply all fields. For a repair plan, include the zero-based `record_index` and the full original record as hexadecimal `reviewed_tile`, including its three-byte header and any trailing bytes.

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

### Copy a detailed resolution

In **Expert → Resolutions**, use **More… → Copy** for a saved row. For edits still in a dialog, choose **Copy timing**, wait for the copied resolution and clock to appear, then choose **Cancel**. The timing stays in this tab. Copying leaves the document unchanged and needs no free source slot. For example, a 4,096-pixel-wide calculation can be copied out of the base editor for review in DisplayID even though the base descriptor cannot store it.

Under **+ Add** or **Insert above**, choose **CRU starting timing** to fill the manual controls without copying an existing timing. CRU calculates a new signal from the first base timing’s size and scan. When the edited list is empty this uses the original first base timing, or 1024 × 768 if both lists are empty. The reference sizes have fixed starting rates. Other sizes use a 60 Hz calculation selected by the input type and horizontal porches, with the clock rounded down to a quarter MHz. This initial calculation uses EDID clock precision even if the destination is DisplayID. Check the resulting signal before applying. **Reset** restores the opening fields.

Select the receiving **Resolution block** and, if applicable, the **DisplayID timing list**.

| Action | What to check |
| --- | --- |
| **Paste** beside the list | Appends a copy. A saved row with a matching layout in the current document can transfer byte for byte. Other transfers open a manual calculation. A list with extra descriptor bytes requires a matching layout. A bordered timing cannot move or copy directly between the EDID 1.4 base and CTA or VTB when the same bytes would change the totals. |
| **More… → Paste here** | Replaces a separate-sync or DisplayID timing, even in a full list. The receiver keeps its stereo and display settings. A changed DisplayID pixel grid gets a new inferred picture aspect. For a composite-sync destination use **Edit → Paste with CRU metadata** and review the conversion to digital separate sync. |
| **Edit** or **+ Add** → **Paste timing** | Transfers the signal and compatible metadata. It stops if the destination would count the copied borders differently. Type I and VII can share stereo and, at unchanged dimensions, the copied picture aspect. Check the receiver’s image size and color flags. |
| **Edit** or **+ Add** → **Paste with CRU metadata** | Uses CRU’s metadata rules below. Inspect the size, aspect and sync polarities under **Review changes** before accepting. |

For **Paste with CRU metadata**, a nonzero stereo mode transfers only within the same timing type. Across EDID, Type I and Type VII, a nonzero source leaves the receiving stereo mode in place. Mono clears it. EDID takes the source borders, or zero from DisplayID. Selecting a direct VESA formula after pasting recalculates the timing without reusing the pasted borders. CRU derives the image size in millimetres by dividing the active width and the lines per field by four and rounding down. A 1920 × 1080 interlaced timing gives 480 × 135 mm. These values can differ from the physical screen size. In a `program_timing` plan, set `"cru_image_size": true` for the same calculation on the encoded EDID timing. Omit both explicit image dimensions.

CRU writes a DisplayID picture aspect of 1:1. In records with a preference flag, EDID clears the preference and a compatible DisplayID timing supplies its own. Type VII revision 2 uses that bit for 4:2:0. The editor keeps the receiver’s setting when the bit has a different meaning.

When changing timing types, CRU requires even interlaced active lines and sync width and odd vertical blanking. Pasting into EDID rounds an odd vertical front porch down to an even frame count while keeping the total. The editor refuses a result of zero lines per field.

To preserve composite sync, use **More… → Edit wire fields**. To convert an existing composite signal, choose **More… → Convert to separate sync (CRU rules)**. You can edit this calculation and use **Copy timing** before applying it. **Paste with CRU metadata** also allows a composite source or destination. In the guided calculator, open **Advanced: timing location & options** and select **Convert composite sync to digital separate sync and derive image size as active/4 mm (CRU 1.5.3)** for the specific slot. In a `program_timing` plan, set `cru_image_size` to `true` for that conversion. CRU interprets bits 1 and 2 of the last descriptor byte as horizontal and vertical polarity, then writes digital separate sync. This can change the kind of signal the display needs to accept. Check both polarities and the image size in the review.

### Manual timing and vertical total

With `"method": "manual"`, supply each axis’s front porch, sync width, polarity and one of total, blanking or back porch inside `manual`. Use horizontal pixels and full-frame vertical lines. For an interlaced EDID descriptor, use even vertical active, front porch and sync counts and an odd vertical total. Provide one frequency source, either `refresh_hz` alongside `method`, or `h_rate_khz` or `pixel_clock_khz` inside `manual`.

Use **Calculate timing** in either calculator to check the signal before making a change. It shows clock, horizontal and vertical rates, active counts, porches, sync widths and polarities, blanking and totals. CRU truncates rates to three decimal places. When the vertical rate differs at higher precision, the editor also shows the calculated value to five decimal places. Both values come from the same clock and totals. An edit clears the previous calculation. A result can exceed a slot’s capacity. **Review changes** shows the signal decoded from the proposed bytes and checks the destination.

In either browser calculator, select **Lines per field** to enter interlaced base EDID, CTA or VTB timings as in CRU. This works in **Manual** and **Vertical total calculator (QFT)** (Quick Frame Transport). A 1080i timing with 1,125 lines per frame shows a height of 540 and a total of 562. Each pair of fields adds one blanking line, so the full-frame total is 2 × 562 + 1. Switching units preserves the signal. If any count cannot convert exactly, the fields stay unchanged. DisplayID, reviews and saved plans use full frames.

In either browser calculator, **Specify** starts at **Back porch** for both axes. This keeps the porches fixed when you edit the active width or height. Select **Total** to keep the line or frame length fixed, or **Blanking** to hold the blanking interval.

Enable **Link axis constraints** to use one choice for both axes as in CRU. Linking starts with the horizontal choice. Changing either selector converts both amounts while preserving the timing. If either conversion fails, complete the active dimensions and porches first. Clear the checkbox to use independent choices. In QFT the calculator still solves the vertical total. Saved plans use the constraints supplied for each axis.

**Calculate from** chooses which frequency to hold when you edit the geometry. The dialog starts with the vertical rate. Opening a timing or changing the frequency source alone preserves the exact clock. Both dialog paste actions round the copied clock up to the receiving format’s precision. For example, 148,501 kHz in Type VII becomes 148,510 kHz in Type I. Pasting and **Reset** retain the frequency source, axis choices and link setting. **Reset** restores the values from when the dialog opened.

In Quick fix, select a destination and placement before switching a completed preset to Manual. Moving the timing to another position within the same format preserves its exact clock.

When entering Manual from a CRU preset with vertical rate selected, the calculator keeps your requested refresh. For example, Automatic PC at 1920 × 1080 and 59.94 Hz encodes 148,360 kHz in a base EDID timing. The measured rate is about 59.9434 Hz. Switching to Manual and setting horizontal total to 2240 uses the requested 59.94 Hz, giving 151,050 kHz. Rates derived from a manually edited clock use three decimal places, truncated as in CRU. Review shows the measured rate.

Correct invalid inputs before switching. When switching scan modes, inspect the full-frame height, vertical front porch, sync width, total and field frequency. The raw descriptor editor uses encoded field units instead.

Both browser calculators track progressive and interlaced rates separately. With vertical rate selected, switching 1080p at 30 Hz to interlaced gives 60 fields per second. If you edit a porch and switch back, the calculator restores 30 Hz. If you change the field rate to 50 Hz instead, switching back uses 50 Hz progressive.

When you switch a base EDID, CTA or VTB timing from progressive to interlaced, both calculators follow CRU 1.5.3. An odd height doubles. A width at least twice the height also doubles the height, except for 480 and 576 lines. A 1080-line timing with a vertical front porch, sync and back porch of 4, 5 and 36 keeps its height and changes those counts to 4, 10 and 31. For example, 3440 × 1440 becomes 3440 × 2880 interlaced. Check the displayed height before applying. Switching straight back restores the original dimensions.

DisplayID keeps the full-frame height. Enter an even height for interlaced timing. To specify 3440 × 1440 interlaced directly, select interlaced scanning first and then enter 1440 lines. Timing plans always use the height supplied in the plan.

The [vertical total example](examples/vertical-total.json) adds a 1920 × 1080 timing to the sample’s DisplayID list. The **Vertical total calculator (QFT)** takes both refresh rate and pixel clock. It determines the vertical total, so omit the vertical total, blanking and back porch. An interlaced total uses an odd number of full-frame lines.

- **Trim clock to target refresh** is the initial setting in both browser calculators. With 2,200 pixels per line, 297,010 kHz and a 60 Hz target, the calculator finds 2,250 lines. It then selects the lowest clock step that reaches the target, giving 297,000 kHz and exactly 60 Hz.
- **Keep entered pixel clock** retains 297,010 kHz for the same 2,250 lines, giving about 60.002 Hz. The calculator selects this setting when you enter from Manual with the pixel clock or horizontal rate selected.

In a plan, set `"adjust_pixel_clock": true` inside `manual` to trim the clock or `false` to keep it. Existing plans that omit the flag keep the entered clock.

Run `edid-wizard modify fixtures/lg-g4-oled.bin --plan examples/vertical-total.json -o vertical-total.bin --dry-run` to review this change without writing a file.

## File interchange and CRU

[Custom Resolution Utility](https://www.monitortests.com/forum/Thread-Custom-Resolution-Utility-CRU) manages Windows display overrides through the registry. EDID Wizard applies overrides through Linux DRM or firmware. It does not edit the Windows registry, restart Windows drivers, create executable installers or flash a monitor.

| Format | Read | Write |
| --- | --- | --- |
| `bin` | Open a complete binary EDID (`.bin` or `.edid`). For a partial CRU BIN, choose [Resolve defaults](#resolving-cru-default-extensions) or **CRU file copy…**. | Complete binary EDID. Use `cru-bin` to retain unresolved slots in a partial copy or template. |
| `dat` | Phoenix or EEdit byte tables. Use **Resolve defaults** to fill gaps or **CRU file copy…** to keep them. Without a base use **Copy extensions** or **CRU indexed file copy…**. | Complete addressed table by default. Optionally leave selected extensions to CRU. |
| `txt`, `hex`, `csv` | Supported hexadecimal byte encodings | Spaced rows, contiguous hex or one CSV row per block. Of these three formats, TXT and CSV allow CRU default extensions. |
| `inf` | Monitor `EDID_OVERRIDE` data | Monitor override text, optionally omitting unchanged extensions. No signing or installation. |
| `exe` | Recognized CRU installer EDID slot, up to eight blocks | No |
| [Model profile](INSTALL.md#share-a-model-change-in-one-file) (`.json`) | Automatic detection in offline Open, inspect, diff, edit and resolution copy. Reads the complete edited EDID. | `export-model` saves the original, edited EDID and default positions. |

A model profile is specific to EDID Wizard. Review its hashes and listed default positions. File copies use the saved bytes from the source display. Only an explicit `persist-model --profile` installation review substitutes each recipient’s own blocks. To test on a display, start from a fresh read of that display.

**File → Open file** opens an independent offline document. To compare a complete file with the display you just read, use [Review file for display](QUICKSTART.md#make-a-change) on the unedited browser copy. The comparison includes the base identity and every extension. A changed identity can prevent activation. For a selective transfer, use **Import / Copy / Plan… → Copy from file** or **Copy extensions** instead. When an indexed import changes timing references in retained extensions, the review lists those extensions separately from the imported ones.

An import never executes the source file. For a CRU installer, **Open file** reads one complete EDID from the 1,024-byte data slot. **CRU file copy…** also accepts a partial slot. If an unused part of the template occupies a declared extension, the reader checks the exact CRU 1.5.3 suffix before treating it as missing. This check covers the unused data only. It cannot authenticate a program.

Input files are bounded to 4 MiB. A complete EDID has up to 256 physical blocks including the base. Use `--input-format` when automatic detection is ambiguous. Choose `--output-format` explicitly when converting files. A filename suffix alone does not change the encoding.

For a full comparison in the terminal, use `--import-complete` on its own. The imported file supplies every block and all identity fields. Review the differences against the original before saving.

```bash
edid-wizard modify original.bin --import-complete complete.dat -o reviewed.bin --dry-run
```

A text or CSV byte table can begin with the hexadecimal column numbers `00` through `0F` in order. Remove other unrecognized headings first.

Supply one complete display at a time. CRU 1.5.3 has eight physical slots, including the base. Keep files within that limit for use in CRU. Ordinary import requires every declared block starting at zero. It rejects mixed displays, missing slots and invalid checksums. Inspecting a partial BIN does not fill missing blocks. For checksum damage, see [Recover a file with damaged checksums](TROUBLESHOOTING.md#recover-a-file-with-damaged-checksums).

Block maps list physical extension types. [EDID 1.3](https://glenwing.github.io/docs/VESA-EEDID-A1.pdf#page=7) uses a map at block 1 for multiple conventional extensions and a second at block 128 when needed. [EDID 1.4](https://glenwing.github.io/docs/VESA-EEDID-A2.pdf#page=16) makes maps optional and can store data at block 128 even with a first map. Mapped documents end by block 254. The HDMI Forum count override uses the first three data bytes in a CTA extension at block 1 and keeps the base extension count at one. It is available with two or more data extensions. Removing the last additional extension also removes the override. The legacy HDMI record belongs in the first CTA extension, which may follow a block map. The HDMI Forum record follows it immediately. The SCDB form requires physical block 1.

```bash
edid-wizard modify fixtures/lg-g4-oled.bin --output-format dat -o sample.dat --confirm
edid-wizard modify sample.dat --input-format dat -o roundtrip.bin --confirm
cmp fixtures/lg-g4-oled.bin roundtrip.bin
```

### Resolving CRU default extensions

A partial CRU BIN or a [Windows INF override](https://learn.microsoft.com/en-us/windows-hardware/drivers/display/overriding-monitor-edids) can leave some extension blocks to the monitor. In a CRU BIN, an interior default occupies 128 zero bytes. Trailing defaults can be absent. Linux needs the actual bytes. Use **Resolve defaults** only when you know the missing blocks were intentional. A file cut short at a block boundary can look the same.

1. Read the display or open a complete original from the same display and input. Start with an unedited copy. A live read may already include an override.
2. Choose **Expert → Resolutions → Import / Copy / Plan… → Resolve defaults** and select the **CRU override file**. The override must contain base block 0. Its manufacturer, product code, numeric serial and manufacture date bytes must match the original.
3. Check **Restored from the original** and the full diff. Each listed extension comes from the same physical position in the original. For example, if the override declares three extensions and supplies only blocks 0 and 2, the editor copies blocks 1 and 3. Applying the result changes only the browser copy.

An exact file copy with block 1 omitted can store the full extension count in its base. If the original’s first CTA block supplies the same HDMI Forum count, **Resolve defaults** restores that block and sets the base count back to one with a new checksum. It refuses conflicting counts or a damaged base. The partial file stays untouched.

For a 16-column DAT, the eight rows of each supplied block must be consecutive, with ascending hexadecimal byte offsets. **Resolve defaults** accepts gaps only between complete 128-byte blocks after a complete base. For example, after the base row at `0070`, the next row can start at `0100` to supply block 2 and restore block 1 from the original. Declared trailing blocks can also come from the original. Ten-column DAT input must be contiguous. A table without a base belongs in [Copy extensions](#copying-one-or-more-indexed-extensions).

For the CLI, replace both input names with your own files. Preview first, then use `--confirm` in place of `--dry-run` to save a new file.

```bash
edid-wizard modify original.bin --resolve-defaults override.inf -o complete.bin --dry-run
```

Use this action on its own. For an addressed DAT with a base block, replace `override.inf` with `override.dat`. Add `--json` to read the restored positions in `restored_blocks`. The result contains a fixed copy of the data. If the original changes, resolve the override again. Ordinary export and device checks still apply.

### Export a CRU file with default extensions

Ordinary BIN, DAT, TXT, CSV and INF exports include every block. Leave the optional boxes unchecked for a self-contained file. To omit selected extensions, start with the complete original from the same display and input. Keep the manufacturer, product code, numeric serial and manufacture date unchanged. The complete edit must pass file checks. In **File → Export file → CRU files, templates & extension export**, leave **Save an offline draft** unchecked and choose **CRU partial binary (.bin)**, **Phoenix (.dat)**, **Text (.txt)**, **CSV (.csv)** or **Monitor INF (.inf)** under **File format**. Under **Use original extensions in CRU**, select the positions to omit. CRU leaves these positions to the Windows driver. Check the list again after moving a block. Changing the file format clears the selection.

For example, on a three-extension original, this change to the base gamma leaves blocks 1 and 3 to CRU.

```bash
edid-wizard modify original.bin --gamma 2.3 --output-format dat \
  --default-extension 1 --default-extension 3 -o transfer.dat --dry-run
```

With those choices the DAT includes the edited base, a blank 128-byte position for block 1 and the original block 2. It ends before block 3. CRU 1.5.3 addresses seven physical extensions, counting any block map. You can select only eligible blocks unchanged at their current original positions. An HDMI Forum extension count above one requires the first CTA block to stay explicit. The editor checks cross-block references and verifies that [resolving the file](#resolving-cru-default-extensions) against the original reproduces every reviewed byte and exactly the selected positions.

Use `--json` to compare `default_extensions`, the complete binary’s `sha256` and the partial file’s `output_sha256`. Replace `--dry-run` with `--confirm` after review. Use `txt` or `csv` in place of `dat` and change the output name for the other text formats. The same positions stay blank or are omitted. With `--output-format inf`, each selected block’s `EDID_OVERRIDE` row is omitted entirely, even when higher-numbered blocks follow. For a partial binary use `--output-format cru-bin --default-extension N`. Choose at least one eligible extension. The output uses zero blocks for interior defaults and stops at the last supplied block. Ordinary `bin` and `hex` require every block. Linux cannot activate a partial file. `resolved_can_activate` describes the complete candidate against that original. Read the connected display again before use. Keep both the original and the complete binary because CRU can normalize fields and a different monitor or input may supply different data.

### Prepare a template for missing extensions

In **File → Export file → CRU files, templates & extension export** (Expert mode only), select **Save an offline CRU template**. Choose the template format. A template is incomplete. Keep the complete document and the original separately.

- To let the matching original supply an existing position, select **Omit current block**. The file leaves out edits to that block. All later positions stay in place. You can do this with all seven slots occupied.
- To reserve additional positions, choose a range under **New default blocks**. Leave it at **None** to keep the current count.
- Review the positions marked blank or omitted. The complete document in the tab stays unchanged.

For example, on an EDID 1.4 file with two independent CTA extensions, this previews a file with the first omitted. The second extension stays in slot 2.

```bash
edid-wizard modify two-extensions.bin --cru-template --draft --default-extension 1 \
  --output-format cru-bin -o template.bin --dry-run
```

For a source with one extension, this command reserves slot 2.

```bash
edid-wizard modify one-extension.bin --cru-template --draft --default-extension 2 \
  --output-format cru-bin -o template.bin --dry-run
```

Check the slot numbers, format and output hash before replacing `--dry-run` with `--confirm`. To add more slots, repeat `--default-extension` without gaps, through at most slot 7. For EDID 1.3 with multiple extensions, [slot 1 must be a block map](https://glenwing.github.io/docs/VESA-EEDID-A1.pdf#page=7). Resolve a missing map from the matching original. Keep the first CTA explicit when it carries an HDMI extension count above one. With no new slots, an explicit map can stay in the file. The restored block types must match the map. When adding slots to a mapped file, omit the map so the matching original can supply it. References in retained data must have known targets. Include the referenced timings or omit the dependent records together. [Resolve the template](#resolving-cru-default-extensions) with a matching complete original that supplies every omitted slot. Verify the reconstructed EDID before using it.

### Copying between displays

To copy one detailed timing, choose **Copy** from that row’s menu and **Paste** in the destination block. The clipboard stays in this tab. A different display or wire format opens a manual review with the copied geometry. For example, a Type VII clock of 148,501 kHz becomes 148,510 kHz in Type I. Confirm the resulting rate and sync settings before applying.

In the resolution calculator, **Copy timing** takes the current calculation even when it cannot fit the source descriptor. You can then cancel without changing the document. In another dialog, **Paste timing** keeps the receiving display’s image size and transfers compatible timing flags. **Paste with CRU metadata** can recalculate the size and convert composite sync. Check the [timing transfer rules](#copy-a-detailed-resolution) before applying. **Reset** restores the original timing and keeps your choice of frequency source and axis constraints.

To replace a separate-sync or DisplayID timing, choose **More… → Paste here** on the destination row. This copies the signal geometry and keeps the destination’s stereo setting. For DisplayID Type I and VII, the destination keeps its picture aspect unless the active width or height changes. In that case the editor derives the aspect from the new dimensions. Neither paste writes to the display.

To copy between open displays, choose **Expert → Resolutions → Import / Copy / Plan… → Copy resolution set**. Switch to the destination draft or open another file in the same tab. Choose **Paste resolution set** and review the full diff before applying. The clipboard holds the source as it was when you copied it. In **11 preset modes only**, the clipboard remembers checked properties that did not fit in the source, including their five range limits. If you free a slot before copying, the review shows which values fit. Only the recipient’s own name and serial can be restored. These omitted choices travel within the tab and are absent from exported files. It uses the source’s choice of name and serial fields while keeping the destination’s text, product identity and HDMI physical address. Use **Clear copied set** to discard this copy. Confirming **More → Clear all tab work** or reloading the page clears all copies in this tab. To undo a paste that was your first edit, use **Reset**. If you had already applied other edits, open **More → History** and choose **Review and restore** on the entry immediately before the paste.

In **Expert → Resolutions → Import / Copy / Plan… → Copy from file**, the default keeps the local name and serial text when present. **Match fields in source file** omits either field when the source omits it. Both choices use only the destination’s text. The CLI applies the copy before other modifier flags. Add `--match-descriptors` to match the source’s field choices.

```bash
edid-wizard modify local.bin --copy-resolutions other.dat -o copied.bin --dry-run
```

For CRU 1.5.3 behavior, open **Compatibility import options** and select **Match legacy 11-mode established list and descriptor order** in **Copy from file**, or select **11 preset modes only** before **Paste resolution set**. This matches the source’s text field choices, packs range, name and serial after detailed timings, and filters the three established timing bytes with `2F CF 00`. This keeps only CRU’s 11 established modes and clears manufacturer timing bits. As in CRU, the first detailed timing is marked preferred. On EDID 1.4 this declares a native format. Check that it matches your display. In a `copy_resolutions` plan set `cru_mask` to `true`.

CRU mode copies the five base frequency limits in the destination’s format. It replaces custom GTF or CVT parameters with the standard EDID 1.3 or 1.4 range fields. It stops if a limit would need rounding or exceed the destination’s range. The frequency flag in byte 24 is set only when an EDID 1.4 range descriptor fits. Review any change to that flag, especially on an older EDID. Leave CRU mode off to keep a compatible source formula.

To reproduce CRU’s selective file import before display normalization, use `--cru-file-layout` with EDID 1.3 or 1.4 files of up to eight blocks each. The working display must be complete. The source must include its base and may leave extension slots unresolved. This keeps the destination’s base identity and native flag. When the source requests a name or serial that was left out of the current document, the browser can use the text retained in that tab. It copies the source’s timing sizes, manufacturer timing bits and supplied extensions, which can include a different HDMI physical address or panel identifiers. This operation produces an offline draft only. Use it separately from other edits and `--cru-mask`.

```bash
edid-wizard modify original.bin --copy-resolutions source.bin --cru-file-layout --draft -o cru-draft.bin --dry-run
```

Review the changes, then replace `--dry-run` with `--confirm` to write a new file.

To use an unsaved source, choose **Copy resolution set** on that document. Switch to the destination in the same tab, then choose **CRU clipboard file copy…**. This uses the bytes that were in the source EDID when you copied it. Later edits, the paste filter and property choices that did not fit in those bytes do not change the source. To include checked properties that did not fit, use **Paste resolution set** and review the destination slots.

In **File → Export file → CRU files, templates & extension export**, select **CRU file copy…** (with no pending edits). The destination is the working EDID, including edits already applied in this tab. Compare the SHA-256 hashes. For a complete file, expand **See every changed byte**. For a partial file, check the declared count, copied blocks and default positions. **Download offline draft** saves `edid-cru-copy-draft.bin` separately. Your open document and display settings stay unchanged.

To copy from a partial file with a base while leaving the missing blocks unresolved, use the same **CRU file copy…** action. The source may come from another display. An omitted middle block keeps its physical position. The last supplied block ends the binary even if the base declares more. For an extension-only DAT or INF use [CRU indexed file copy](#keep-exact-indexed-blocks-in-an-offline-file).

```bash
edid-wizard modify original.bin --copy-resolutions partial.inf --cru-file-layout --draft --output-format cru-bin -o partial-copy.bin --dry-run --json
```

Verify `copied_blocks`, `default_extensions`, `declared_count` and `output_sha256` before replacing `--dry-run` with `--confirm`. Resolve the saved file against the recipient’s original and review the complete result before use. Ordinary `bin` output requires every block.

To restore the defaults before copying, load the matching unedited original, choose **Copy from file** and select **Resolve original extensions first**. Check which blocks were restored before applying. This step fills missing blocks before transferring the timings, then keeps those positions and their exact bytes. It stops if a block differs from the original or a reference would point to a different timing. You can use it with or without **Match CRU 1.5.3**. For a complete import of the override’s base and supplied extensions, use [Resolve defaults](#resolving-cru-default-extensions) instead.

```bash
edid-wizard modify original.bin --copy-resolutions partial.inf --resolve-copy-defaults --cru-mask -o copied.bin --dry-run
```

For a single block, choose **Expert → Extensions → More… → Copy block** on a CTA revision 1–3, VTB version 1 or supported DisplayID section. Open the destination and choose **More… → Paste here** to replace a physical block or **Paste as new** to append it. Review before accepting. Choose **Clear copy** to discard only this extension copy. **More… → Duplicate** works in the current document.

Select **Require all 128 bytes to match** to insist on an exact copy of the selected extension. If local identity, a shared header, a count or a reference would change those bytes, the paste stops. The other blocks may still need updated references, counts or a map. In a plan, set `require_exact` to `true`.

To keep a donor’s complete extension, even when its HDMI address or display identifiers differ, choose **File → Export file → CRU files, templates & extension export → Copy block to offline file…** from the copied block. Select **Add as new block** or the block to replace. Review the bytes before downloading the separate binary. The working EDID stays unchanged. This action copies all 128 bytes or stops when a header, count, block map or timing reference cannot be preserved. Review the donor’s hardware details before using the file elsewhere.

In a plan, use `copy_extension` with the complete source EDID as hexadecimal in `params.source`, its physical block number in `params.source_index` and the replacement block in `params.index`. Omit `index` to append. The `copy_resolutions` operation takes the same complete source and an optional `match_descriptors` boolean. Both operations retain known local identity and HDMI physical address fields. A transfer stops if the destination lacks space or a reference would point to a different timing. For linked modes, copy the resolution lists together.

Normal resolution, extension and indexed transfers preserve the destination’s recognized [Microsoft display usage records](standards/vendor/README.md#framing-and-identifiers) in physical and embedded CTA collections. The editor recognizes versions 1–3 of this vendor-specific data block (VSDB) with a 21-byte payload. Its usage flags and 16-byte identifier stay together. If the destination has none, the copy omits the incoming records. If it has records and the transfer cannot preserve their count, the copy stops. Other lengths and versions remain opaque, so inspect them before sharing a file.

**Copy block to offline file…**, **CRU file copy…**, **CRU clipboard file copy…** and **CRU indexed file copy…** (all inside **File → Export file → CRU files, templates & extension export**) keep supplied extensions intact. This includes any usage flags and 16-byte identifier. Check these records before sharing an offline draft.

### Copying one or more indexed extensions

Open the complete destination and start with its original bytes. In **Expert → Resolutions → Import / Copy / Plan… → Copy extensions**, select a file containing extension blocks only. Use one or more indexed `EDID_OVERRIDE` rows in the same INF section, or a 16-column DAT table with ascending physical offsets. Block 1 begins at `0080`. Each DAT block requires eight consecutive rows. Gaps between whole blocks leave the corresponding destination extensions in place.

Use this CLI option by itself. With `--json`, `copied_blocks` lists the supplied block numbers in order.
Check `relinked_blocks` for retained blocks whose timing references changed to keep pointing to the same timings.
An empty list means no retained block needed an update. Review the new bytes, then replace `--dry-run` with
`--confirm` to save them to a new file.

```bash
edid-wizard modify local.bin --copy-extensions extensions.dat -o copied.bin --dry-run
```

Every supplied block needs an existing destination with the same physical index, type and version. Supported types are CTA revisions 1–3, VTB version 1 and supported DisplayID sections. Legacy CEA revisions 1 and 2 keep their reserved bytes before the detailed timings. Check the donor independently because a partial file cannot establish display identity. The editor keeps local identity and HDMI addressing, checks linked references and reviews the set together. For files containing block 0, use a complete import or **Resolve defaults** as appropriate.

### Replacing the extension list

Use **Expert → Resolutions → Import / Copy / Plan… → Replace overrides** for an extension-only INF or addressed DAT that defines a new list. This replaces the entire extension set, including earlier edits to those blocks. The browser keeps compatible base edits, such as a gamma change, and updates the count and checksum. Restore the original display identity, manufacture date, EDID version, analog or digital input type and physical dimensions first if they changed. The last supplied index sets the count unless physical block 1 carries an HDMI Forum count override. A count that excludes a supplied block is rejected. Missing positions and whole zero-filled DAT blocks take their bytes from the same positions in the original. Supply each new position explicitly if the original has no such block. For EDID 1.3 with multiple conventional extensions, block 1 must be the matching block map.

```bash
edid-wizard modify original.bin --replace-extensions extensions.dat -o replaced.bin --dry-run --json
```

Compare `previous_count` and `replacement_count`. Check `copied_blocks` and `restored_blocks` when present. For example, an override supplying only block 2 on a three-extension original without a count override restores block 1, supplies block 2 and drops block 3. To keep block 3, use **Copy extensions** for a compatible replacement in place. Check the source independently, then inspect the complete result and local hardware fields before saving. In the CLI, use this option on its own and replace `--dry-run` with `--confirm` to save the reviewed file. To undo the first edit in the browser, choose **Reset**. If you made earlier edits, use **More → History → Review and restore** on the entry just before replacement.

### Keep exact indexed blocks in an offline file

Use **File → Export file → CRU files, templates & extension export → CRU indexed file copy…** with an addressed DAT or an INF that supplies extensions without a base. The result keeps the working base except for the extension count and checksum. It copies each supplied block to its physical position, including HDMI addresses and display identifiers. Check the copied and default positions before choosing **Download offline draft**. The document in the tab stays open and unchanged.

If the input supplies only positions 1 and 3, the file has a blank block at 2, even if the open document has a second extension. The last input position sets the count unless the supplied first CTA carries an HDMI Forum count. A whole zero DAT block counts as a default. An INF must omit its row. The limit is seven extension positions, including any block map.

```bash
edid-wizard modify working.bin --replace-extensions rows.inf --cru-file-layout --draft \
  --output-format cru-bin -o indexed-draft.bin --dry-run --json
```

Check `copied_blocks`, `default_extensions`, `declared_count` and `output_sha256`. Replace `--dry-run` with `--confirm` to write a new file. Use `bin` only for complete output. For incomplete files choose `cru-bin`, `dat`, `txt`, `csv` or `inf` and [resolve every default](#resolving-cru-default-extensions) with the matching original. The result still needs independent review against the display.

### Copying an extension-only INF

Use **Expert → Extensions → Block actions… → Copy from INF** on an existing block. Select an INF with exactly one binary `EDID_OVERRIDE` row for that physical block and no base block. The row cannot establish which display it came from. Check the source and review the diff before applying. The transfer keeps local identity and HDMI addressing. It requires the same block type and version, either CTA revision 1–3, VTB version 1 or supported DisplayID. If a timing reference depends on a missing source block, use a complete source EDID.

In the CLI, supply the physical block number after the filename. Use this option on its own. For a single INF row,
`--json` reports the requested block number in `copied_blocks`. Check `relinked_blocks` for other blocks whose timing
references changed. For example, copying block 1 can update timing references in blocks 2 and 3. After review,
replace `--dry-run` with `--confirm` to save a new file.

```bash
edid-wizard modify local.bin --copy-inf-extension override.inf 1 -o copied.bin --dry-run
```

## What the checks establish

Inspection can expose damaged binary extensions and unknown data. Normal export checks structure, references, timing inventory and limits relative to the source. EDID Wizard classifies findings across five validation tiers: `structural_integrity`, `hardware_safety`, `trial_confirmable`, `spec_profile`, and `advisory`. On export, discrete EDID 1.4 additions and DisplayID 2.x-only range additions downgrade to non-blocking `spec_profile` warnings. Other `trial_confirmable` findings (changed tile topologies, numeric serial changes, EDID 1.3→1.4 upgrades, HDMI 2.1 VIC minimum-FRL pairs, advertised DSC 1.2 fits, and sub-floor vertical blanking) are classified separately, and can proceed to live testing, export, or installation only with explicit experimental confirmation (`--allow-experimental` or the confirmation checkbox) under the normal timed trial and recovery failsafes. An intentional `--draft` export still requires valid framing and references. A draft may describe a hypothetical display. Keep it separate from installation files. A saved binary has no persistent approval flag.

For read-only bottleneck and mode-pruning (modes dropped or hidden by the Linux graphics driver) analysis, `diagnose` (`edid-wizard diagnose [target] [--mode WxH@HZ] [--bpc 8|10|12] [--json]`, available in the web editor as **Diagnose limits** from Quick fix, the live **Active signal** strip when connected, or Expert mode's **More → Diagnose limits**) evaluates EDID limits, link bandwidth, and active signal state on both connected displays and offline EDID files without modifying files or displays. Live cable and DSC wire telemetry requires Linux debugfs read permissions (via **Read hardware link details** in the live signal strip or `sudo edid-wizard diagnose`). During live browser trials, the in-session **Probe log** records tested edits, live signal summaries, and outcomes in tab memory only; **Probe log → Export JSON** exports trial metadata and SHA-256 hashes only, stripping raw EDID bytes and display serial numbers while keeping raw candidate bytes strictly in browser tab memory for **Load copy**.

The four document-level probing plan operations below remain strictly protected by default validation (requiring explicit experimental confirmation via `--allow-experimental` or the confirmation checkbox and the normal timed rollback/recovery failsafes whenever an edit exceeds stock or conservative limits), while hard blocks (`display_identity_mismatch`, `edid_interface_type_mismatch`, `edid_version_mismatch`, `no_usable_video_modes`, and structural or driver size limits) cannot be bypassed. Run `edid-wizard catalog --json` for the complete machine-readable schema.

| Plan `type` | `params` (with defaults) | What it changes |
| --- | --- | --- |
| `force_rgb_444` | `strip_y422` (`true`), `strip_y420` (`true`), `strip_y444` (`false`) | Clears advertised YCbCr subsampling flags (and CTA 4:2:0-only blocks when `strip_y420` is `true`, refusing if no usable video modes remain) so drivers prefer full RGB 4:4:4. |
| `unlock_color_depth` | `target_bpc` (`8`, `10`, or `12`, required), `include_y444` (`true`), `include_displayid` (`true`) | Raises digital color-depth declarations across EDID 1.4 base input, HDMI Deep Color / HDMI Forum 4:2:0 and DSC flags, and optionally DisplayID (leaves EDID 1.3 base byte 20 untouched; 10/12-bit HDMI Deep Color requires a nonzero legacy TMDS clock). |
| `remove_hdr_vendor_block` | `kind` (`"dolby_vision"` or `"hdr10_plus"`, required) | Removes matching Dolby Vision or HDR10+ vendor blocks across CTA collections while keeping static HDR10/HLG metadata intact. |
| `strip_audio_for_bandwidth` | `keep_basic_stereo` (`true`) | Replaces CTA/embedded audio blocks with a minimal 2-channel stereo LPCM descriptor (`true`), or removes all CTA/embedded audio blocks and clears the `basic_audio` header flag across CTA revision 2+ blocks (`false`). |

Use `edid-wizard validate candidate.bin --original original.bin --json` to compare file export against an independent original. The result separates `existing_warnings` from `new_warnings`. In all modes, `validate --json` also emits `scope`, `target`, `ok`, `issues`, `warnings`, and `categorized_observations` (plus `signal_stress*` when a baseline is present). Text output labels findings by tier (`Fatal`, `Driver limit`, `Note`, `Warning`).

For a readable DisplayID 1.x section, the editor can report two compatibility warnings based on `edid-decode` 1.32.0. One flags product type 0 in the first section. The other flags a missing preferred DisplayID timing, even if the base EDID has one. The preference check requires a fully decoded 1.x-only chain with a timing that can carry the preference bit. A list of timing codes alone cannot set it. These warnings do not by themselves prevent export or activation.

For a new signal, the editor checks the original scan and clock limits. A static DisplayID range can constrain blanking and interlace. An adaptive refresh range alone cannot establish support for a fixed timing. On an [EDID 1.4 discrete display](https://glenwing.github.io/docs/VESA-EEDID-A2.pdf#page=28), you can rearrange the listed signals. During activation, each additional timing and each explicit fractional companion must have support in the original display data. This also applies to declarations that generic Linux DRM skips. Widening a descriptor or changing the continuous frequency flag in the candidate cannot supply new evidence of support.

A standard resolution stores a size and refresh rate. Linux may calculate the blanking and pixel clock from the display’s range descriptor. If the review shows two clocks, check the larger one before using the mode. In a [secondary GTF example](standards/timing/README.md#secondary-gtf), the same 1920 × 1200 entry at 100 Hz gives 302.980 MHz with full arithmetic and 522.589 MHz in the Linux calculation. A 400 MHz limit rules out that edit. The original bytes can still be inspected in a draft.

For the established 1152 × 870 timing at 75 Hz, [Linux DRM](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_edid.c.html#628) can use 1152 × 864 instead. The inventory retains the declared Macintosh mode. Validation also accounts for the Linux mode’s 108 MHz clock. An interlaced timing can be present in the EDID and absent from the driver’s mode list.

Activation also checks [signals newly visible to Linux](standards/linux/README.md#modes-that-become-visible-after-an-edit) against the original display’s limits. For example, a 1024 × 768 detailed timing at 56.12 MHz can hide a standard timing because both round to 60 Hz. Removing the detailed timing can expose the 65 MHz signal. With a 60 MHz pixel clock limit, the file can pass export but activation is blocked.

[Generic Linux DRM v6.19](standards/linux/README.md#how-linux-interprets-video-modes) reads a 20-byte Type VII timing in a native DisplayID 2.x block but skips its CTA-carried form. Leaving the CTA entry unchanged during a gamma edit exposes no new mode. Moving or copying it into native DisplayID can expose a new mode even when every timing byte is identical. If that mode exceeds the uncompressed HDMI link budget, the file can still pass normal export while activation is refused.

In CTA revisions above 3 or a DisplayID CTA collection with a nonzero revision or reserved bits, the editor can show Video Format Data Blocks and DisplayID timings that Linux skips. You can keep those records unchanged or remove them. They cannot establish support for the same mode elsewhere. Video codes and detailed timings that Linux reads still count.

The refresh limit defaults to nominal ±0.5 Hz half-up matching (so modes such as 60.021 Hz, 60.32 Hz, or the 60.002 Hz VIC 6/7 alternate stay under a 60 Hz cap). Pass `--cap-refresh-strict` (or `"strict": true` in a plan) to filter strictly by the encoded rate. When the generic Linux reader could reintroduce such a mode through frequency inference, the editor also restricts inference. Review the complete timing list before applying the cap.

For DisplayID 2.x, new range and interface records must keep the reserved bits clear. A CTA 4:2:0 video list or capability map that identifies supported timings requires a zero minimum 4:2:0 pixel rate in the interface record. Removing that restriction while retaining a global 4:2:0 depth may broaden support. [The DisplayID checks](standards/displayid/README.md#interface-depth-and-restricted-420-modes) cover physical and embedded CTA collections.

A device change independently checks the connected display. For new HDMI modes, the bandwidth check considers an uncompressed 8-bit signal (including audio overhead via `audio_stream_for_edid()`) and explicit 4:2:0-only transmission; when a mode exceeds that budget, it also checks 26 documented HDMI 2.1 VIC minimum-FRL pairs and advertised DSC 1.2 capabilities, classifying fits as `trial_confirmable` (blocked by default, and permitted only with explicit experimental confirmation under the normal trial and recovery failsafes). It does not predict a negotiated compression ratio, higher color depth, DisplayPort lane configuration, cable quality, GPU policy or an actual picture. [Safety principles](PRINCIPLES.md) and [troubleshooting](TROUBLESHOOTING.md) explain the consequences.

After clearing a temporary override, `override-status` can show a connected port with no readable EDID. It reports the stored override separately and marks it inactive. If the snapshot contains a prior override, [verify that the same display reports a readable EDID](TROUBLESHOOTING.md#undo-a-temporary-override) before trying to restore it.

If the CLI cannot verify an installation result, it shows any reported installation IDs and backup paths and directs you to `persist-status`. Check the [installation status](QUICKSTART.md#verify-and-keep) before confirming or removing anything. For a group, check every display, even if only one result is missing.

For reference, see [VESA standards](https://vesa.org/vesa-standards/) and the [Linux EDID documentation](https://docs.kernel.org/admin-guide/edid.html). For an independent decoding and conformance check, use [edid-decode](https://manpages.debian.org/unstable/edid-decode/edid-decode.1.en.html) with `edid-decode --check timing.bin`. A warning on the original may predate your edit.
