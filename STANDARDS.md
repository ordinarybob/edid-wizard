# Editing and standards

The web interface and CLI share the same document editor. Run `edid-wizard catalog --json` for the operation names, parameter types, timing methods and code tables in the installed version. A named record in the inspector may have a raw editor only.

The [standards directory](standards/README.md) connects individual fields to published editions, section numbers, local code and independent test cases. It includes the commands to repeat the checks offline. Some entries document restrictions on access or differences between implementations. A passing check covers the listed cases only.

## Choosing the right list

In **Expert**, **All modes** shows where each mode comes from. Use **Resolutions** to edit timing lists, **Extensions** to work with data blocks, and **Fields** for focused changes. Review pending field edits before changing list positions. A resolution may be advertised in several places.

If you start adding a video mode, audio format or resolution in **Expert → Fields**, choose **Add** or **Cancel** before opening **Quick fix** or **Installations**. Other pending field edits stay in place.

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

When setting the base manufacturer code to `CID`, include all three manufacturer ID bytes in the first CTA Product Information Data Block (PIDB) or supply a DisplayID 2.x Product Identification record. An embedded CTA record counts. The product name is optional.

### Choose a destination for a new entry

Under **Extensions**, select the CTA section or expand a CTA collection inside DisplayID. To change an existing record, use its own **Edit** control. When room or speaker-location data appears more than once, select the individual record. A single decoded record also opens with its current values from **CTA controls…**. Use **CTA controls…** to add a video mode or audio format. In **Destination list**, choose **Automatic**, **New list**, or a record with space. Opening the list first pins the new entry to that record. In **Fields**, the same chooser targets the first physical CTA extension.

At 31 TV resolutions, 30 4:2:0-only resolutions or 10 audio formats, the list’s **Add** button is disabled. You can still edit entries. If the extension has space, choose **New list** as above. For 4:2:0-only entries, **CTA controls… → 4:2:0-only TV resolutions** starts a new list directly.

For DisplayID, start a Type I or Type VII resolution list from **DisplayID controls…**. In **Resolutions**, choose **All detailed resolutions** to see timings across records or select one record in **DisplayID timing list**. **+ Add**, **Add raw** and **Paste** target the selected list. If its timings contain extra bytes, both add buttons are hidden. Start a separate list for new timings. **Paste** into the extended record requires a timing copied from the same document with a matching descriptor layout. A record cannot acquire a new revision just to fit incompatible timing flags.

The menus count records from 1. In a CTA plan, `record_index` is the zero-based physical position among **all** records in that collection, including other record types. To start a separate list in `add_video_mode` or `add_audio_format`, pass `create: true` without a record index. Adding a separate record also takes space for its header. A full selected list will never silently redirect the change to a different one.

### Inserting an extension

When you add a CTA block to a display with DisplayID, the new CTA block comes before DisplayID. A new block map can also change the physical indices. Review the extension list again before using a physical index in a later plan step. The editor keeps an existing selection attached to its surviving records.

For [HDMI](standards/hdmi/README.md), place all DisplayID extensions after the last physical CTA extension. Include each in the HDMI Forum extension count override (HF-EEODB) or list it in a block map. The first map ends at block 127. To map later extensions, use a second map at block 128.

Checked export and activation reject new violations of these rules. The editor identifies HDMI from the base EDID, a DisplayID 1.x HDMI-A or HDMI-B interface, or a legacy HDMI vendor record in a physical CTA extension. An embedded vendor record alone is insufficient. These layout checks exclude displays identified as DisplayPort in the base EDID or DisplayID. Activation retains the original display’s requirements even if an edit removes its HDMI identification.

HDMI 2.1b Amendment A2 §10.3.11 lists CTA, block map and DisplayID extensions. Within DisplayID it allows Type I timings (`0x03`) and VESA DMT bitmaps (`0x07`). You can preserve other records with a warning that HDMI sources may ignore them. If every timing in a Type I-only section fits an 18-byte CTA descriptor, the editor recommends listing them in CTA. Check the preferred timing separately.

A [DisplayID 2.1a](standards/displayid/README.md) extension uses the structure byte `0x20`. The 1.3 generation uses `0x12`. New sections use a 121-byte payload including fill. In a mixed document the 1.x sections precede the 2.x sections. Check both sets of timings if you need an older host to find a mode.

Keep Type I detailed timings in 1.x sections and Type VII in 2.x sections. A file can contain both generations in separate sections. If a record is in the wrong generation, the inspector keeps its position and shows the warning. Linux may still read the timing. Remove the misplaced record or recreate it in the correct section, then review the result. You can save a draft during repair. A misplaced record cannot establish support for a new mode or a device trial.

### Convert a single DisplayID section

In **Expert → Extensions**, choose **Convert to DisplayID 2.0** on an eligible `0x12` section. The document must have exactly one DisplayID section with a 121-byte data area and a section count of zero. The first record must start with a preferred Type I detailed timing. All timing records must use revision 0 or 1, progressive scan, no stereo and a defined aspect code. The only other permitted records are revision 0 embedded CTA collections (`0x81`).

The editor converts Type I to Type VII in place. It preserves the timing order, sync settings, embedded CTA records and exact pixel clocks. Horizontal and vertical totals cannot exceed 65,535. A clock above 16,777,216 kHz cannot fit Type VII.

- **Generic display.** An unspecified product type (0) needs 32 free bytes for a new Display Parameters record (`0x21`). Choose **Panel scan direction** and **Speakers**. Confirm the first timing’s native pixel dimensions and the displayed red, green, blue and white coordinates against the actual panel. An sRGB flag alone cannot establish the panel’s native colors. Each xy pair must be distinct, both coordinates positive and their sum at most one. If the current values fail those checks, use **Edit base chromaticity** to enter verified panel values before converting. Choose **Review changes** and inspect the result. The new panel declaration can pass file export and still fail the device check.
- **Test equipment.** Product type 1 keeps its designation and needs no panel inputs. **Convert to DisplayID 1.2** converts a matching `0x20` test equipment section back to Type I. Every Type VII clock must be an exact multiple of 10 kHz. Other product types and a general downgrade of a 2.x display are unsupported.

For an edit plan, use `edit_list` with `group` set to `extension`, the physical `block` and `action` set to `to-displayid-2` or `to-displayid-1`. A generic display upgrade also needs `native_pixels` as `[width, height]`, `confirmed_native_rgbw` as the eight exact base EDID CIE 1931 xy values in red, green, blue, white order, and `panel_features` as the scan code 0–7 plus 128 when speakers are **Not integrated**. For example, 128 means left to right, top to bottom, without integrated speakers.

If you upgraded an unchanged original section, use **Reset block** before editing that section further. Reset checks that repeating the conversion from the original would reproduce the current bytes. For a new or previously edited section, use **History → Review and restore** in this tab to restore a saved copy of the whole document from before conversion.

If you plan to use the file on Windows too, check the [descriptor selection rules](standards/displayid/README.md). Windows 11 may ignore a converted section that lacks identification, display parameters or the required native timing. Conversion preserves existing information and cannot supply missing panel data.

### Convert a timing-only extension

In **Expert → Extensions**, select a CTA revision 3 or VTB-EXT version 1 block. Choose **Convert to VTB** or **Convert to CTA** and review the comparison. The editor keeps the physical block number and every 18-byte detailed timing in order. It updates the block map when present. **Reset block** restores the block from the original document.

Conversion stops if it would discard other descriptors, CTA data or flags, VTB standard or CVT entries, or change native timing assignments or references. A plan uses `edit_list` with `group` set to `extension`, the physical `block` and `action` set to `to-vtb` or `to-cta`. Omit `source`, `source_block` and `index`.

### Convert a TV resolution list

In **Expert → Extensions**, expand the CTA video record and use **Convert to 4:2:0 only** or **Convert to regular TV resolutions**. The entire list changes in place, including in a CTA collection inside DisplayID. Review any updated references and any new color requirements. A reversible encoding change does not prove the display can use the new format.

Expand the resolution count on a video record to add, edit, reorder or remove a single entry in either kind of list. A 4:2:0-only entry can be named in a video preference, but it occupies no position in a 4:2:0 capability map. Removing the last instance of a VIC also removes references that need it. For a reserved code, select the exact row to remove it.

Check the exact CTA video identification code (VIC) when a mode needs 4:2:0 over HDMI. VICs 118 and 120 share a 4K120 timing but have different aspect ratios. Mapping VIC 118 alone leaves VIC 120 without that option. Linux DRM uses the last capability map and only the first 64 regular entries, even for an all-modes map. The editor also checks the 4:2:0-only list. Adding a VIC or moving it past entry 64 can pass file export yet block activation if Linux has no usable way to send that mode.

In an edit plan, use `add_video_mode`, `set_video_mode`, `move_video_mode` or `remove_video_mode` with `y420_only` set to `true` for a 4:2:0-only list. Set `record_index` to the data block's zero-based position and `index` to its local row where applicable. A removal also checks `vic` against the selected row. Set `position` to insert or `new_index` to move. To edit the complete list in one operation, use `set_y420_video_modes`. To start another list, use **CTA controls… → 4:2:0-only TV resolutions** or set `create` to `true` with at least one VIC and no `record_index`. Use **Edit** on the record header to replace the whole list. Inside **Show N resolutions**, each **Edit** changes one entry.

A 4:2:0-only list holds 1–30 entries. Resolve reserved or duplicate codes, shared 4:2:0 map entries and HDMI references before converting. The editor checks that a reverse conversion would recover the starting bytes. In a plan, use `edit_list` with `group` set to `video`, `action` set to `to-y420` or `to-video`, the physical `block` and zero-based record `index`. For a collection inside DisplayID, include its `collection_index`.

### Restore or clear a list

Use the list controls in **Resolutions** and **Extensions** to restore an individual entry or a whole list from the original document. A saved extension keeps its original block number through moves and block-map changes. New extensions have no saved source. Use **Reset list** for records that refer to other modes so their references are reviewed together. When other timings have moved, the editor reconnects saved preferences and 4:2:0 capability maps to the surviving modes. A whole CTA reset also updates the shared native timing count and retains Basic Audio when another collection needs it. After a cross-format paste, **Reset block** restores the original CTA revision 3, VTB or DisplayID block at the selected extension’s current position. The editor updates the block map and keeps other edits. If exact restoration would redirect a timing reference or discard protected display data, resolve the conflict first or review a reset of the entire extension list. A sublist reset requires the original block type and revision. Check the comparison for changes to preferences, native flags and references. Clearing a dependent list can require removing its references first.

In **Resolutions → All detailed resolutions**, **List… → Delete all** and **Reset list** affect every Type I or VII timing list in the selected DisplayID section. To work on one list, select it under **DisplayID timing list**. Open **List…** on that record and choose **Delete all** or **Reset from original record**. A reset requires a compatible original at the same position with different contents. After deletion the view returns to **All detailed resolutions**.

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

### HDMI Forum versions

EDID Wizard uses only version 1 of the HDMI Forum vendor-specific data block (HF-VSDB) or sink capability data block (HF-SCDB) to determine link limits or edit individual fields. You can inspect other versions and preserve their bytes. If either the original or the candidate contains an unsupported version, checked export and activation are blocked, even for an unrelated change. Choose **Save an offline draft** or use `--draft` to keep the edit.

### CTA records and display limits

If a CTA record fails to decode, **Quick fix** and **Expert** identify its block and byte offset. Before limiting refresh rate, VRR or color depth, inspect the record in **Expert → Extensions**. Use **Record… → Edit raw bytes** to repair it or **Record… → Remove** to drop it. Review the changes before applying them.

The editor hides field controls for AMD FreeSync versions above 3, Dolby audio versions other than 1 and unrecognized Dolby Vision layouts. For Dolby Vision versions 0 and 2, you can edit the target luminance PQ codes. Version 1 stores luminance directly. A complete replacement payload starts with `46 D0 00` and determines which fields appear.

In **Quick fix → Limit color depth**, select **Remove Dolby Vision from this EDID** for limits below 12 bits per component. If the editor cannot verify the Dolby Vision profile, every depth limit requires explicit removal.

### HDMI latency

In **Expert → Fields → HDMI VSDB (1.4) → Latency**, clear a recorded time to mark it unknown. Enter `0` for no delay. Times run from 0 to 500 ms in 2 ms steps. In **Expert → Extensions**, open the HDMI record’s **Edit… → HDMI latency** dialog. In the corresponding support menu, choose **Unknown latency** to clear a time or **No** to mark the signal unsupported. Leave that time blank for either choice.

In a `set_hdmi_latency` plan step, use `"unknown": ["video", "interlaced_audio"]` in `params` to mark those two times unknown. You can also set `"audio_ms": 0` for no audio delay and `"interlaced_video_supported": false` for unsupported interlaced video. These four values encode as `00 01 FF 00`. Omit the time and support flag for each channel listed in `unknown`.

### HDMI audio

In **Expert → Extensions → CTA controls → HDMI audio**, set the stream count and leave the descriptor list empty for multistream audio. New blocks use the short form from HDMI 2.1b Amendment A2 §10.3.3, Table 10-10. Edits retain the count byte in older blocks. In a plan, omit `descriptors` from `set_hdmi_audio` to preserve existing rows or send `[]` to remove them.

For [legacy HDMI 3D audio](https://www.astrodesign.co.jp/english/astro/Update/model/VA-1845/Manual_Ver1_00_UtilitySoft.pdf#page=152), select LPCM or One Bit Audio, 9–32 channels, sample rates and a shared speaker layout. LPCM uses sample sizes. One Bit Audio uses a format-specific byte.

In **CTA controls… → Add audio format**, choose the format and any extension first. **Use CRU defaults** fills the visible fields for that codec. Review channels, rates and profiles against your receiver before applying. The button is unavailable for DRA, which has no named preset in CRU 1.5.3. Existing descriptors and saved plans keep their values.

In **Expert → Fields → Add Audio Format**, changing **Format** or **Format Code Extension** clears **Codec flags**. Choose at least one sample rate. The form submits only rates available for that codec and remembers earlier selections if you switch back.

For [MPEG-H audio](standards/audio/README.md), activation requires one original descriptor to cover the selected rates, profiles and level together. If it advertises both profiles, you can keep either one. You can lower a maximum within levels 1–5. Level 0 means unspecified and matches only 0.

For HDMI audio, a legacy HDMI vendor record also counts when it appears inside DisplayID. More than two channels of One Bit Audio need speaker positions in the first Speaker Allocation Data Block. Activation checks these positions in both file order and Linux order, where physical CTA extensions come first.

For CTA LPCM 3D, use **Add audio format** with format 15 and extension 13 (1–32 channels). On HDMI, include **Room configuration** even for two channels. Above two channels, both regular LPCM and LPCM 3D require speaker positions in the first Speaker Allocation Data Block. A later block cannot supply missing positions.

Speaker presets replace bits 0–19 and preserve bits 20–23. For example, applying `legacy-7.1` to `FF FF AF` yields `4F 00 A0`.

In **Room configuration**, you can keep or clear reserved speaker mask bits 19–23 already present in the record. You cannot add new ones. In **Speaker locations**, moving an unchanged row keeps its original bits. If a row has a reserved speaker ID, choose a defined ID before changing or duplicating it. ID 31 requires coordinates. If two inactive rows look identical but have different reserved bits, deleting just one can be ambiguous. Use **Record… → Edit raw bytes** to select the intended bytes and verify the change.

The room speaker mask and the active speaker locations can describe different layouts. For 3D LPCM, provide enough channels for the larger layout. A display might advertise nine active locations and a 9.1.6 mask, requiring 16 channels. The [audio evidence](standards/audio/README.md) identifies the layout and the edition used to interpret it.

### Manual codes in CRU files

CRU displays the encoded DSC chunk value. With DSC enabled, enter 1 KiB for code 0 and 6 KiB for code 5.

In **Expert → Extensions**, expand a CTA video list and choose **Add TV resolution** or **Edit**. To start a separate list, choose **CTA controls… → Add video mode** and set **Destination list** to **New list**. In the **VIC** menu, choose an unassigned code to keep an offline draft. You can also set `allow_unassigned` to `true` in `add_video_mode`, `set_video_mode` or `set_y420_video_modes`. The unassigned values are 0, 128 and 220–255 in this CTA edition. To write byte 129, select VIC 1 and set **Native resolution** to **Yes**. Bytes 129–192 are native encodings of VICs 1–64. They cannot be used as independent codes. Replace or remove any unassigned values before using normal export.

In **Expert → Extensions**, open the HDMI record and choose **Edit… → HDMI resolutions**. Use **Add HDMI resolution** to add a code, change it in its row, move it with the arrows or choose **Remove**. You can also edit **Video codes** as a comma-separated list. The record holds at most seven distinct codes if space permits. HDMI codes 1, 2, 3 and 4 require CTA modes 95, 94, 93 and 98 respectively. Unassigned codes require **Allow unassigned codes in offline draft** for each edit.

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

A refresh cap also filters [18-byte descriptors in CTA extensions](https://www.scribd.com/document/800341552/ANSI-CTA-861-I-Errata-Updated) (Annex A.2.11.1). It removes excessive rates from Established Timings III (`0xF7`), three-byte CVT (`0xF8`) and additional standard timings (`0xFA`). Ordinary and reduced-blanking 60 Hz choices are checked separately. Empty lists disappear and unused space at the end is zero-filled. Other descriptors stay intact. Only detailed timings count toward native timing counts and detailed timing references.

On DisplayPort and eDP, Linux may derive its variable refresh interval from an EDID 1.4 continuous frequency flag and a range-only descriptor. The same descriptor also limits fixed rates. When narrowing the interval would exclude a retained fixed mode, apply the refresh cap first and then set the narrower interval. Turning variable refresh off clears the flag for that descriptor. This can stop Linux from inferring additional modes. Inspect the resulting mode list before keeping a trial.

A DisplayID Adaptive-Sync descriptor can use zero as its encoded minimum. To turn VRR off in a plan, set both bounds of the VRR goal to zero. A new or changed Adaptive-Sync maximum needs an advertised CVT reduced blanking v3 timing at that nominal rate. An exact refresh cap can remove the matching timing if its actual clock puts it above the ceiling. The editor then checks for a lower matching maximum and removes a descriptor that no longer has one. Check the remaining ranges in the preview.

With HDMI Forum VRR enabled, a zero maximum follows the active progressive timing at 50 Hz or above. A new fixed maximum must be achievable with the advertised timings and link. Fast Vactive can extend that fixed limit when the display also declares negative MVRR support. Linux activation also checks the rates DRM derives from the listed timings and the modes it infers from frequency ranges. Switching to zero fails activation if either set of rates would widen the original range. Neither supplies evidence for a higher fixed maximum.

For example, a 2560 × 1440 DisplayID Type X standard CVT timing at nominal 100 Hz can yield 99.974 Hz in the file and 100.012 Hz in Linux. If a 110 Hz cap removes the only timing supporting a fixed 100 Hz VRR maximum, switching to zero would let Linux exceed the old maximum. The cap disables HDMI VRR in that case. It can retain a mode-dependent range when both the listed and Linux rates fit.

[AMD FreeSync over HDMI](standards/vendor/README.md#freesync-limits) has its own minimum and maximum. Narrowing a version 3 range preserves a lower legacy maximum and refuses a new minimum above that fallback. A changed FreeSync interval of 10 Hz or less triggers an advisory about the reviewed amdgpu driver. The HDMI Forum setting is independent. When editing **FreeSync range** from the record or **CTA controls…**, **Enabled → Leave unchanged** keeps a disabled record off. In a `set_freesync_range` plan step, specify `"enabled": false` to keep it off.

An enabled FreeSync record above version 3 or longer than 21 payload bytes disables the refresh and VRR limits in **Quick fix** and **Expert**. The length includes the three-byte vendor ID and excludes the CTA header. Linux DRM ignores longer records. You can still edit the range in a longer version 1–3 record under **Expert → Extensions**. The length alone does not block color depth limits.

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
- In **Expert → Extensions**, **DisplayID product** and **Tiled display layout** accept decimal product codes or `0x` followed by one to four hexadecimal digits. For CRU’s hexadecimal `1234`, enter `0x1234` or `4660`. In JSON plans, use `"product_code": 4660` with an integer value.
- In **Tiled display layout**, column and row start at zero. Subtract one from each CRU location, keeping the grid size unchanged. For example, the right tile in a 2 × 1 grid is column 1, row 0. Use a pixel multiplier of 1–255 for nonzero bezels. DisplayID 2.x also requires it for a single enclosure even when all bezels are zero.
- Removing a tile record or reordering DisplayID sections can change [which tile Linux sees](standards/linux/README.md#which-tile-linux-sees). If the newly selected tile has a different layout or identifier, the editor blocks activation. You can still export a valid file. An identical fallback or removal with no tile left does not trigger this check.
- For an interlaced preset, specify full-frame dimensions and the field rate. Review both field and frame information. A strict refresh limit uses actual signal rates and their applicable alternates. For example, 60.32 Hz exceeds a 60 Hz cap even if a menu rounds it to 60. Linux can also generate a slightly faster alternate. The alternate for VICs 6 and 7 is about 60.002 Hz, so an exact 60 Hz limit removes those entries.
- The legacy HDMI TMDS clock uses 5 MHz steps through 340 MHz. Zero leaves the clock unspecified. Deep Color and dual-link DVI require an explicit legacy clock. The Forum maximum character rate covers rates above 340 MHz, in 5 MHz steps through 600 MHz. Zero leaves the legacy limit in effect. A Forum limit of 600 MHz cannot by itself authorize 297 MHz if the legacy limit is 225 MHz. Higher TMDS rates require SCDC.
- To reproduce a nonstandard HDMI clock offline, open **Expert → Extensions** and choose **Edit…** on the HDMI or HDMI Forum record. Choose **HDMI TMDS clock** or **Max TMDS character rate**. Set **Allow unassigned codes in offline draft** to **Yes** to enter any byte value as 0–1275 MHz in 5 MHz steps. In a plan, set `allow_unassigned` to `true` on `set_hdmi_tmds_clock` or `set_max_tmds_character_rate` and save with `--draft`. The choice resets when you reopen the dialog. Checked export and display tests still enforce the original limits.
- The FRL and DSC FRL fields use codes 0–9. Zero disables the corresponding link mode. Codes 1–6 indicate 9, 18, 24, 32, 40 and 48 Gbit/s. [HDMI 2.2](https://www.hdmi.org/spec/hdmi2) adds 64, 80 and 96 Gbit/s. [Linux DRM](https://kernel.googlesource.com/pub/scm/linux/kernel/git/torvalds/linux/%2B/141b164bbe186423e295b139e40e8e2d11cf1341/drivers/gpu/drm/drm_edid.c#6170) maps codes 7, 8 and 9 in both fields to four lanes at 16, 20 and 24 Gbit/s each. Keep each at or below the original value and DSC FRL at or below FRL. The GPU, driver, cable and display must all support the actual link.
- When enabling HDMI DSC 1.2, choose nonzero values for both FRL rates and a slice selector from 1 to 7. Use selector 3 or higher for a display with DSC and either 8K50A or 8K60A. The [8K check](standards/hdmi/README.md) distinguishes these 10-bit 4:2:0 formats from modes with a different aspect ratio. Checked export and activation reject new inconsistencies, including DSC settings left enabled after compression is turned off. An unrelated edit can retain an inherited issue.
- To turn off compression, open the HDMI Forum record, choose **Edit… → Display stream compression 1.2** and set **Enabled** to **No**. This clears the DSC format flags, DSC FRL rate, slice selector and chunk code. The main FRL rate and Quick Media Switching (QMS) flags stay unchanged. The same applies to `--dsc off` and **HDMI Forum features → DSC 1.2 → No**. In **Expert → Fields**, unchecking **DSC 1.2** disables the three DSC transport controls and excludes their pending edits from preview. Recheck it before applying to restore those edits.
- DSC slice selections use catalog codes. `set_dsc_max_chunk_bytes` takes `chunk_kb` from 1 through 64 KiB for the total compressed line. The six-bit code stores the size minus one. An input of 0 resets the code without adding a missing field. For a stored code of 0, **Fields** shows 0 KiB with DSC off and 1 KiB when you enable it. The code itself stays unchanged. A missing byte stays blank. The toggle preserves a size you entered manually.
- HDMI VRR uses a 1–48 Hz minimum and an explicit 100–1023 Hz maximum, or a zero maximum that follows the video modes. Setting both fields to zero disables the range and clears Cinema VRR, Negative MVRR, Quick Media Switching (QMS) and both QMS target frame rate flags. M Delta and Fast Vactive stay unchanged. AMD FreeSync uses a separate encoding.
- In **Quick fix → Adjust HDR** and **Expert → Fields**, a minimum luminance in cd/m² must be positive and at most 1% of the encoded peak. Entering 50 cd/m² for the peak stores code 1, about 51.095 cd/m². A minimum of 0.51 fits. A minimum of 0.511 exceeds the limit. This applies whether you edit the two values together or separately.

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

In either browser calculator, **Specify** starts at **Back porch** for both axes. This keeps the porches fixed when you edit the active width or height. Select **Total** to keep the line or frame length fixed, or **Blanking** to hold the blanking interval. You can choose each axis independently. Saved plans use the constraints they supply.

**Calculate from** chooses which frequency to hold when you edit the geometry. The dialog starts with the vertical rate. Opening a timing or changing the frequency source alone preserves the exact clock. **Paste timing** rounds the copied clock up to the receiving format’s precision. Both **Paste timing** and **Reset** keep your frequency source and geometry choices. Reset restores the original timing values.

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
| `bin` | Open a complete binary EDID (`.bin` or `.edid`). For a partial CRU BIN, use [Resolve defaults](#resolving-cru-default-extensions). | Complete binary EDID only |
| `dat` | Phoenix or EEdit byte tables. Use **Resolve defaults** for gaps between whole blocks, or **Copy extensions** for indexed extensions without a base. | Complete addressed table by default. Optionally leave selected extensions to CRU. |
| `txt`, `hex`, `csv` | Supported hexadecimal byte encodings | Spaced rows, contiguous hex or one CSV row per block. Only TXT and CSV allow optional CRU default extensions. |
| `inf` | Monitor `EDID_OVERRIDE` data | Monitor override text, without signing or installation |
| `exe` | Recognized CRU installer EDID slot, up to eight blocks | No |

**Open file** opens an independent offline document. To compare a complete file with the display you just read, use [Review file for display](QUICKSTART.md#make-a-change) on the unedited browser copy. The comparison includes the base identity and every extension. A changed identity can prevent activation. For a selective transfer, use **Copy from file** or **Copy extensions** instead. When an indexed import changes timing references in retained extensions, the review lists those extensions separately from the imported ones.

An import never executes the source file. Input files are bounded to 4 MiB. A complete EDID has up to 256 physical blocks including the base. Use `--input-format` when automatic detection is ambiguous. Choose `--output-format` explicitly when converting files. A filename suffix alone does not change the encoding.

A text or CSV byte table can begin with the hexadecimal column numbers `00` through `0F` in order. Remove other unrecognized headings first.

Supply one complete display at a time. CRU 1.5.3 has eight physical slots, including the base. Keep files within that limit for use in CRU. Ordinary import requires every declared block starting at zero. It rejects mixed displays, missing slots and invalid checksums. Inspecting a partial BIN does not fill missing blocks.

Block maps list physical extension types. [EDID 1.3](https://glenwing.github.io/docs/VESA-EEDID-A1.pdf#page=7) uses a map at block 1 for multiple conventional extensions and a second at block 128 when needed. [EDID 1.4](https://glenwing.github.io/docs/VESA-EEDID-A2.pdf#page=16) makes maps optional and can store data at block 128 even with a first map. Mapped documents end by block 254. The HDMI Forum count override uses the first three data bytes in a CTA extension at block 1 and keeps the base extension count at one. It is available with two or more data extensions. Removing the last additional extension also removes the override. The legacy HDMI record belongs in the first CTA extension, which may follow a block map. The HDMI Forum record follows it immediately. The SCDB form requires physical block 1.

```bash
edid-wizard modify fixtures/lg-g4-oled.bin --output-format dat -o sample.dat --confirm
edid-wizard modify sample.dat --input-format dat -o roundtrip.bin --confirm
cmp fixtures/lg-g4-oled.bin roundtrip.bin
```

### Resolving CRU default extensions

A partial CRU BIN or a [Windows INF override](https://learn.microsoft.com/en-us/windows-hardware/drivers/display/overriding-monitor-edids) can leave some extension blocks to the monitor. In a CRU BIN, an interior default occupies 128 zero bytes. Trailing defaults can be absent. Linux needs the actual bytes. Use **Resolve defaults** only when you know the missing blocks were intentional. A file cut short at a block boundary can look the same.

1. Read the display or open a complete original from the same display and input. Start with an unedited copy. A live read may already include an override.
2. Choose **Expert → Resolutions → Resolve defaults** and select the **CRU override file**. The override must contain base block 0. Its manufacturer, product code, numeric serial and manufacture date bytes must match the original.
3. Check **Restored from the original** and the full diff. Each listed extension comes from the same physical position in the original. For example, if the override declares three extensions and supplies only blocks 0 and 2, the editor copies blocks 1 and 3. Applying the result changes only the browser copy.

For a 16-column DAT, the eight rows of each supplied block must be consecutive, with ascending hexadecimal byte offsets. **Resolve defaults** accepts gaps only between complete 128-byte blocks after a complete base. For example, after the base row at `0070`, the next row can start at `0100` to supply block 2 and restore block 1 from the original. Declared trailing blocks can also come from the original. Ten-column DAT input must be contiguous. A table without a base belongs in [Copy extensions](#copying-one-or-more-indexed-extensions).

For the CLI, replace both input names with your own files. Preview first, then use `--confirm` in place of `--dry-run` to save a new file.

```bash
edid-wizard modify original.bin --resolve-defaults override.inf -o complete.bin --dry-run
```

Use this action on its own. For an addressed DAT with a base block, replace `override.inf` with `override.dat`. Add `--json` to read the restored positions in `restored_blocks`. The result contains a fixed copy of the data. If the original changes, resolve the override again. Ordinary export and device checks still apply.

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

In the resolution calculator, **Copy timing** takes the encoded result of the values in the open dialog. You can then cancel without changing the document. In another timing dialog, **Paste timing** fills the manual fields, with compatible stereo, border and preference settings. DisplayID Type I and VII also share the picture aspect when you keep the copied width and height. Use **Edit raw fields** for composite sync. The selected display keeps its own image dimensions, including when you append a timing from another display. Check any color flags at the destination. **Reset** returns to the values at dialog open.

To replace an existing detailed timing, choose **More… → Paste here** on the destination row. This copies the signal geometry and keeps the destination’s stereo setting. For DisplayID Type I and VII, the destination keeps its picture aspect unless the active width or height changes. In that case the editor derives the aspect from the new dimensions. Neither paste writes to the display.

To copy between open displays, choose **Expert → Resolutions → Copy resolution set**. Switch to the destination draft or open another file in the same tab. Choose **Paste resolution set** and review the full diff before applying. The clipboard holds the source as it was when you copied it. It uses the source’s choice of name and serial fields while keeping the destination’s text, product identity and HDMI physical address. Use **Clear copied set** or reload to empty this clipboard. To undo a paste that was your first edit, use **Reset**. If you had already applied other edits, open **History** and choose **Review and restore** on the entry immediately before the paste.

In **Expert → Resolutions → Copy from file**, the default keeps the local name and serial text when present. **Match fields in source file** omits either field when the source omits it. Both choices use only the destination’s text. The CLI applies the copy before other modifier flags. Add `--match-descriptors` to match the source’s field choices.

```bash
edid-wizard modify local.bin --copy-resolutions other.dat -o copied.bin --dry-run
```

For a single block, choose **Expert → Extensions → Copy** on a CTA revision 3, VTB or DisplayID section. Open the destination and choose **Paste here** to replace a physical block or **Paste as new** to append it. Review before accepting. The copy stays in this tab until you clear it or reload. **Duplicate** works in the current document.

In a plan, use `copy_extension` with the complete source EDID as hexadecimal in `params.source`, its physical block number in `params.source_index` and the replacement block in `params.index`. Omit `index` to append. The `copy_resolutions` operation takes the same complete source and an optional `match_descriptors` boolean. Both operations retain known local identity and HDMI physical address fields. A transfer stops if the destination lacks space or a reference would point to a different timing. For linked modes, copy the resolution lists together.

Resolution sets, single extensions and indexed transfers preserve the destination’s recognized [Microsoft display usage records](standards/vendor/README.md#framing-and-identifiers) in physical and embedded CTA collections. The editor recognizes versions 1–3 of this vendor-specific data block (VSDB) with a 21-byte payload. Its usage flags and 16-byte identifier stay together. If the destination has none, the copy omits the incoming records. If it has records and the transfer cannot preserve their count, the copy stops. Other lengths and versions remain opaque, so inspect them before sharing a file.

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

Use `edid-wizard validate candidate.bin --original original.bin --json` to compare file export against an independent original. The result separates `existing_warnings` from `new_warnings`. Without an original or connector the command checks the file against itself and reports a single warning list.

For a readable DisplayID 1.x section, the editor can report two compatibility warnings based on `edid-decode` 1.32.0. One flags product type 0 in the first section. The other flags a missing preferred DisplayID timing, even if the base EDID has one. The preference check requires a fully decoded 1.x-only chain with a timing that can carry the preference bit. A list of timing codes alone cannot set it. These warnings do not by themselves prevent export or activation.

For a new signal, the editor checks the original scan and clock limits. A static DisplayID range can constrain blanking and interlace. An adaptive refresh range alone cannot establish support for a fixed timing. On an [EDID 1.4 discrete display](https://glenwing.github.io/docs/VESA-EEDID-A2.pdf#page=28), you can rearrange the listed signals. During activation, each additional timing and each explicit fractional companion must have support in the original display data. This also applies to declarations that generic Linux DRM skips. Widening a descriptor or changing the continuous frequency flag in the candidate cannot supply new evidence of support.

For the established 1152 × 870 timing at 75 Hz, [Linux DRM](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_edid.c.html#628) can use 1152 × 864 instead. The inventory retains the declared Macintosh mode. Validation also accounts for the Linux mode’s 108 MHz clock. An interlaced timing can be present in the EDID and absent from the driver’s mode list.

Activation also checks [signals newly visible to Linux](standards/linux/README.md#modes-that-become-visible-after-an-edit) against the original display’s limits. For example, a 1024 × 768 detailed timing at 56.12 MHz can hide a standard timing because both round to 60 Hz. Removing the detailed timing can expose the 65 MHz signal. With a 60 MHz pixel clock limit, the file can pass export but activation is blocked.

[Generic Linux DRM v6.19](standards/linux/README.md#how-linux-interprets-video-modes) reads a 20-byte Type VII timing in a native DisplayID 2.x block but skips its CTA-carried form. Leaving the CTA entry unchanged during a gamma edit exposes no new mode. Moving or copying it into native DisplayID can expose a new mode even when every timing byte is identical. If that mode exceeds the uncompressed HDMI link budget, the file can still pass normal export while activation is refused.

In CTA revisions above 3 or a DisplayID CTA collection with a nonzero revision or reserved bits, the editor can show Video Format Data Blocks and DisplayID timings that Linux skips. You can keep those records unchanged or remove them. They cannot establish support for the same mode elsewhere. Video codes and detailed timings that Linux reads still count.

The refresh limit uses the encoded rate. For example, a nominal 60 Hz mode may run slightly above 60 Hz. When the generic Linux reader could reintroduce such a mode through frequency inference, the editor also restricts inference. Review the complete timing list before applying the cap.

For DisplayID 2.x, new range and interface records must keep the reserved bits clear. A CTA 4:2:0 video list or capability map that identifies supported timings requires a zero minimum 4:2:0 pixel rate in the interface record. Removing that restriction while retaining a global 4:2:0 depth may broaden support. [The DisplayID checks](standards/displayid/README.md#interface-depth-and-restricted-420-modes) cover physical and embedded CTA collections.

A device change independently checks the connected display. For new HDMI modes, the bandwidth check considers an uncompressed 8-bit signal and explicit 4:2:0-only transmission. It does not predict a negotiated compression ratio, higher color depth, DisplayPort lane configuration, cable quality, GPU policy or an actual picture. [Safety principles](PRINCIPLES.md) and [troubleshooting](TROUBLESHOOTING.md) explain the consequences.

After clearing a temporary override, `override-status` can show a connected port with no readable EDID. It reports the stored override separately and marks it inactive. If the snapshot contains a prior override, [verify that the same display reports a readable EDID](TROUBLESHOOTING.md#undo-a-temporary-override) before trying to restore it.

If the CLI cannot verify an installation result, it shows any reported installation IDs and backup paths and directs you to `persist-status`. Check the [installation status](QUICKSTART.md#verify-and-keep) before confirming or removing anything. For a group, check every display, even if only one result is missing.

For reference, see [VESA standards](https://vesa.org/vesa-standards/) and the [Linux EDID documentation](https://docs.kernel.org/admin-guide/edid.html). For an independent decoding and conformance check, use [edid-decode](https://manpages.debian.org/unstable/edid-decode/edid-decode.1.en.html) with `edid-decode --check timing.bin`. A warning on the original may predate your edit.
