# DisplayID in EDID

The [VESA DisplayID 2.1a standard](https://vesa.box.com/v/VESADisplayID) dated 18 March 2024 is the primary source for the current 2.x rules. The [UEFI registry](https://uefi.org/PNP_ACPI_Registry) and the [VESA FAQ](https://vesa.org/faqs/) both identify this edition. The [edition catalogue](https://android.googlesource.com/platform/external/libdisplay-info/+/refs/heads/upstream-main/README.md) distinguishes 1.3, 2.0, 2.1 and 2.1a. This review used public material and the supplied CRU reference. No standards document, decoder source or private monitor bytes are included.

Run the offline checks from a checkout or release tree with Python 3.10 or newer. Point the last argument at the directory containing `edid_wizard`.

```sh
python3 -I -B standards/displayid/check.py .
```

The checker uses only the Python standard library and the selected application source. It constructs synthetic EDIDs, independently calculates both checksums and compares decoded modes to fixed values. It never contacts a display, driver, running service or network.

## What a writer needs to get right

- DisplayID 1.3 uses structure byte `12` in hex. DisplayID 2.1a still uses `20`. Data blocks inside the structure have separate revisions. The current publication distinguishes the native format from a DisplayID section embedded in a 128-byte EDID extension.
- In the [v4l-utils 1.32.0 decoder](sources.csv), legacy tags `02`, `06`, `0e` and `10` expect revision 1. That decoder reads revision 0 with a warning. Type IV examples use `01`, `41` and `81` for DMT, CTA and HDMI. DisplayID 1.3 §4.4.4 labels the Type IV summary revision 0 but its prose and Table 4-23 describe revision 1. Treat the warning as decoder advice.
- New sections use 121 bytes including fill, an internal checksum at offset 126 and `90` in hex at offset 127. Each embedded 2.x extension count is zero. The first 2.x section carries the primary use case. Later ones clear it. A new generic display uses 2. CRU 1.5.3 writes both versions and fixed sizes this way but clears the use case too.
- When both generations are present, CTA comes first, followed by 1.x and then 2.x. The [VESA workshop example](https://www.vesa.org/wp-content/uploads/2023/11/VESA-October-2023-Seoul-Workshop-Presentations.pdf#page=46) shows this order for an Adaptive-Sync display. Editing the chain keeps each generation’s first header independent and recalculates the physical map. A new CTA can therefore land before the previous last extension. Read back the physical list before addressing a subsequent edit by block number.
- DisplayID 2.1a Table 3-1 on page 33 reserves tags `00` through `1F` in hex for legacy structures. A 2.x section containing any of these tags needs repair before normal export or activation. Inspection preserves each record and its physical position, including any timings a Linux driver might see. Section 4.3.1 on page 58 compares the Type I and VII clock fields in descriptor bytes 0–2. It gives the Type VII unit only.
- DisplayID 2.1a §4.13, Table 4-58 defines the embedded CTA collection (`81h`). [edid-decode](https://android.googlesource.com/platform/external/edid-decode/+/9e5323dfc606646b2c5a179562f587c1ac14761d/parse-displayid-block.cpp#1335) expects revision zero and no flags. [Linux](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_edid.c.html#5110) scans these records by tag. The editor shows the bounded CTA data even with a nonzero revision or reserved flags and prevents field edits inside that collection. Offline drafts may retain it. Export and activation allow inherited bytes, removal or repair, and reject new, changed or duplicated unsupported collections.
- In a CTA Type VII block, `T7IL` must be zero ([CTA-861-I §7.5.17.1 p. 162](../cta/sources.csv)). A field edit cannot silently switch an imported interlaced timing to progressive scan. Use **Record… → Edit raw bytes** to repair the entire timing. This restriction also applies inside an embedded CTA collection. Native DisplayID Type VII keeps its own scan bit.
- The [legacy checks](#legacy-decoder-advice) compare the initial 1.x product type and preferred timing flags with an independent decoder. They preserve the original bytes.
- The first 2.x timing has priority. Bit 7 of the Type VII timing options marks preference in revisions 0 and 1. Revision 2 uses the same position for 4:2:0. A 2.x display declares its parameters and at least one Type VII timing. Incomplete drafts can carry observations while the author is building them. The prior 1.x data blocks are optional in an EDID extension.
- When present, product identification goes first in the initial 2.x section. A 2.x display with a non-VESA vendor block or tiled topology needs this record even when the dependent block is in a continuation. A 1.x identity cannot supply it. Export and activation reject new or additional violations. A draft can retain them during repair.
- DisplayID 2.x product names are ASCII. The week field permits 1 through 52, zero for unknown, or 255 to mark a model year. A declared year ranges from 2015 to 2255. Section 4.1.4 describes zero as the unused year even though Table 4-5 groups zero with reserved values. The reader represents an unused year as absent. A model-year tag needs a declared year. The [identity checks](../identity/check.py) also cover the alternative CTA carrier and the base manufacturer identifier.

The [2.1a coexistence rule](https://vesa.box.com/v/VESADisplayID) in §2.1 gives a source that supports structure 2.0 a clear choice when declarations conflict. It uses the 2.0 information. The editor keeps both values visible. One offline example reads 1280 × 720 from the older section and 1920 × 1080 from the newer one. The choice a connected host makes requires a host observation.

## Legacy decoder advice

[VESA DisplayID 1.3](https://app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/file/204570761737) uses structure `12h` in Table 2-5. Appendix B on pages 98–100 makes every record optional in an EDID extension. Each extension carries one section. Examples 3 and 4 retain an older `10h` header and place the same power-sequencing block in two different layouts. The [offline checks](check.py) locate the section checksum at byte 14 (`86h`) before exterior fill and at byte 126 (`16h`) after interior fill. Both EDID checksums are `90h`.

The [Granite River Labs overview](https://www.graniteriverlabs.com.cn/technical-blog/vesa-displayid-1-3-overview/) corroborates `12h` near Figure 5 and illustrates identity and timing records in Figures 10–14. Its discussion of DisplayPort testing combines a `79h` area with exterior fill. A 128-byte EDID extension has no room after a section of that size except for the EDID checksum. The checker varies the Type I preference bit independently of `26h` and `79h` areas. It rejects a bad section sum even if the EDID checksum passes.

[DisplayID 1.3 E1](https://app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/file/204570742825) corrects the Type I and II description on pages 3–4. Type I uses 20 bytes and Type II uses 11. A block with a 248-byte payload can hold 12 or 22 full descriptors respectively. In an EDID extension with a three-byte block header and no other records, the maxima are five and ten. The checks pass the larger cases to the descriptor reader only. Type VI uses 14 bytes, or 17 when byte 2 bit 6 indicates aspect and size information. The dedicated layouts in §4.4 take precedence here over inconsistent summary labels.

Section 4.1 defines a three-letter vendor and little-endian product and serial fields. A new `12h` product name uses ASCII under §4.1.6. The editor preserves a readable inherited UTF-8 name, including the exact byte count, during unrelated edits. An unofficial `13h` header keeps its previous UTF-8 handling. The year range remains a compatibility choice because Table 4-4 reserves early codes that the 2006 example uses. The [identity tests](../../tests/test_displayid_records.py) cover new names, retained text and changes outside the counted name.

For interface tag `0Fh`, §4.12.1 on page 72 assigns the upper nibble. Values `7h` and `8h` identify HDMI-A and HDMI-B. Value `Ah` identifies DisplayPort. [The editor’s precedence checks](../../tests/test_hdmi_displayid_order.py) also cover conflicting inputs.

Tables 4-30 and 4-31 specify ten bytes for a DMT bitmap and eight for a CTA bitmap. A short bitmap in a `12h` section remains readable. A no-op keeps every byte. Changing a flag, including by capping the refresh rate, fills out the bitmap with zeros. A full section may need space cleared before the change will fit. [The checks](../../tests/test_displayid_records.py) cover the last byte that fits, overflow by one byte and the retained mode positions.

Table 4-83 refers back to the three-character vendor identifier in §4.1.1 for the `7Fh` vendor block. Checked export and activation reject a newly malformed prefix in revision 0 of a `12h` section. The editor leaves the vendor-specific tail and unknown revisions untouched. A correctly shaped identifier cannot establish who owns it.

[DisplayID 1.3 Tables 4-18 and 4-20](https://app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/file/204570761737) on pages 34–35 and 38 place the preference flag in descriptor byte 3 bit 7 for both Type I and Type II. Bits 6–5 select mono, stereo, user-dependent stereo or a reserved code. [edid-decode 1.32.0](sources.csv) reads these fields in `parse-displayid-block.cpp` at lines 310–354 and 427–445. The [compatibility probe](check.py) uses a `11h` header for all 16 combinations. It preserves the fields and excludes the reserved code from mode support. The 1.3 revision history on page 11 dates the 1.1 release but does not reproduce its bit assignments. Those assignments remain unverified for the 1.1 edition.

For structure `12h`, DisplayID 1.3 Table 2-7, [Linux DRM](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_displayid_internal.h.html#73) and [libdisplay-info](https://emersion.pages.freedesktop.org/libdisplay-info/libdisplay-info/displayid.h.html) call product type zero an **extension section**. This describes the DisplayID header. The separate Product Identification record contains manufacturer and model information. [Linux reads the first section as the base](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_displayid.c.html#157). A zero in that position draws an edid-decode compatibility notice. The same zero is expected in a continuation.

[edid-decode in v4l-utils 1.32.0](sources.csv) checks the preferred timing list separately from the base EDID. EDID Wizard reports an empty preference list when an intact 1.x chain contains a decoded timing that can express a preference. A mark anywhere in that chain satisfies the check. Types I, II, III, V and VI carry the flag. Type IV codes, bitmaps and nested CTA entries alone cannot set it. The editor skips this comparison for mixed generations, inconsistent headers, unreadable sections or section parser warnings. An unrelated issue can still require a separate repair.

[Linux uses Type I bit 7 for preference](https://linux.googlesource.com/linux/kernel/git/torvalds/linux/+/8de994c733c0674466056c8aa8530143ea0e5a96). The Type VII revision 2 change to 4:2:0 does not affect legacy timings. These two 1.x notices describe decoder behavior. The embedded 1.3 record set is optional under §4 and Appendix B. Neither notice changes the saved bytes or independently blocks export or activation. Set product type or preference only when the intended display information is known.

## Native luminance and SDR brightness

DisplayID 2.1a Tables 4-10 and 4-13 describe the panel in record `21h`. Two maxima cover a full white screen and a central 10% white patch. The minimum describes a separate black-level measurement. The three binary16 values must all be positive or all be negative zero. A mode bit distinguishes guaranteed maxima from guidance.

Table 4-55 gives record `2Eh` a different purpose. An embedded DisplayPort panel with luminance-based brightness control must declare it. The connector type alone cannot prove that the panel has this control. Each of its three little-endian binary16 fields can independently carry `00 80` for an unspecified value. The example on page 146 yields these bytes.

| Measurement | Encoded pair | cd/m² |
| --- | --- | ---: |
| Minimum SDR brightness at full coverage | `00 45` | 5 |
| Suggested maximum at full coverage | `D0 5F` | 500 |
| Maximum SDR boost | `DC 65` | 1500 |

Use **Expert → Extensions → DisplayID controls → SDR brightness range** to add this block to a DisplayID 2.x section. To change an existing block, select its **Edit** action. Leaving a field blank on an existing block preserves its value. **Set to unspecified** clears only that field. A newly added block uses the unspecified code for each omitted field.

The suggested maximum is the normal upper setting. A temporary boost can be higher. The editor reports inconsistent relationships across sections and flags boost values above the expected 16,777.215 cd/m² ceiling. It preserves unknown revisions as raw records.

EDID Wizard compares each edited range with a single matching range from the original display. A higher maximum, lower minimum, newly asserted value or stronger guarantee needs corresponding evidence. A native panel value cannot supply a missing SDR limit.

Section 4.2 permits one `21h` block per section. Several sections can therefore report native limits. For activation, EDID Wizard checks every `2Eh` range against all reported native limits. Both full-screen SDR values must exceed each known black level. The suggested maximum may equal the lowest known full-screen maximum. The boost has a separate limit.

For example, if two sections report 400 and 1,000 cd/m², a suggestion of 500 cd/m² conflicts with the first. Lowering it to 400 resolves that conflict, even with a 1,500 cd/m² boost. The editor warns about an existing conflict and blocks activation if an edit introduces a new one. You can still export these examples as files. Measuring the panel requires a photometer.

## Type VII compression

[DisplayID 2.1a §4.3.1, Table 4-17](https://vesa.box.com/v/VESADisplayID) defines the DSC pass-through flag in bit 3 of the Type VII block’s revision and flags byte for revisions 1 and 2. In native DisplayID, `09h` and `0Ah` restrict every listed timing to DSC RGB pass-through at the specified target. Activation blocks advertising such a signal without that restriction unless the original display independently advertises the same signal as an ordinary timing.

In a CTA wrapper, bit 3 must be clear (`02h` for revision 2). The editor decodes `0Ah` for inspection. Checked export and activation reject a newly set pass-through bit in either a physical CTA extension or a nested CTA collection.

For DisplayPort, [Appendix B, Table B-1](https://vesa.box.com/v/VESADisplayID) supplies the compression target. The [DisplayPort check](../displayport/check.py) pairs the timing with a target in another section and checks for missing or conflicting targets. [Linux DRM](https://codebrowser.dev/linux/linux/include/drm/display/drm_dp.h.html#244) separately identifies receiver support for DSC decoding and pass-through in bits 0 and 1 of DPCD address `060h`. The file check cannot establish either capability. See [what Linux reads from the receiver](../displayport/README.md#what-linux-reads-from-the-receiver).

## Stereo and tiled displays

Table 4-40 gives the tile record a 22-byte payload. Tables 4-49 and 4-50 assign a separate 16-byte UUID to ContainerID. The first displayed byte goes first on the wire. A header edit leaves every byte in place. Verifying that the other functions of a physical device report the same UUID requires their identifiers too.

[DisplayID 1.3 §4.14.6.3](https://app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/file/204570761737) permits the full four-byte tile serial range, including zero. [DisplayID 2.0 §4.7.5.3](https://app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/file/229853464160) excludes zero. A blank [CRU serial](../../STANDARDS.md#cru-tile-entry) writes zero, so it can pass export in 1.x and remains a draft in 2.x. [libdisplay-info 0.4.0](https://sources.debian.org/src/libdisplay-info/0.4.0-1/displayid.c#L517) reads zero in 1.x. [edid-decode 1.32.0](https://sources.debian.org/src/v4l-utils/1.32.0-5/utils/edid-decode/parse-displayid-block.cpp#L1096) rejects it in both generations.

The [Linux selection checks](../../tests/test_displayid_tile_activation.py) protect the original hardware grouping. Changing the vendor, product or serial can join unrelated tile groups. A different record can also become visible when another section is removed. Activation blocks changed records and any different tile exposed to [Linux DRM](../linux/README.md#which-tile-linux-sees), even if a file passes export. An unchanged original zero serial can survive a monitor name edit.

[DisplayID 2.1a Table 3-1](https://vesa.box.com/v/VESADisplayID) requires a stereo interface record when a native timing explicitly advertises stereo. The record can be in a continuation of the same generation. A CTA collection inside DisplayID keeps its own timing rules.

The two timing bits distinguish mono, always stereo and a choice between the two. For installation, EDID Wizard compares the requested format with the original display at the specific signal, including any fractional companion. A wide refresh range cannot supply that evidence. The all-timings selector in Table 4-31 also affects Type VIII. For either selector that carries timing codes, the checker resolves each DMT, CTA or HDMI code against its table. It compares the clock, horizontal and vertical totals, sync positions and polarities. An unrelated code cannot supply a missing method. A stereo-only signal also needs independent evidence before the editor can activate it in mono.

The same signal inventory carries DisplayID 4:2:0 and DSC pass-through flags. One descriptor cannot grant these features to another clock. The checks ignore reserved stereo entries as evidence and examine both the nominal and fractional rates.

The 2.x stereo record with tag `27` uses a different parameter layout for each method. The [offline checks](check.py) exercise the seven defined method codes with all four timing selectors from Table 4-31. They check the parameter sizes and values in Tables 4-33 through 4-39. The connector also matters. A VESA standard stereoscopic connector requires sequential polarity zero. The record alone cannot identify that connector.

The tiled display topology block maps each video stream to a tile and gives its position in the grid. [VESA’s 2016 presentation, slide 10](https://www.vesa.org/wp-content/uploads/2016/06/Display-Summit-USA-2016-AMD-VESA-SAH_Final_r1.pdf#page=10) shows a dual-cable DisplayPort example.

For legacy tag `12h`, DisplayID 1.3 Table 4-74 requires bezel information for multiple physical enclosures. Table 4-78 places the positive multiplier at block offset `0Bh`, followed by the top, bottom, right and left sizes. A single enclosure can omit the descriptor. The [libdisplay-info decoder](https://sources.debian.org/src/libdisplay-info/0.4.0-1/displayid.c#L451) is a useful cross-check for reserved bit 5, behavior codes and stale bezel data. The editor preserves inherited codes on unrelated edits and checks new violations on both typed edits and raw replacements. [CRU entry](../../tests/test_cru_tile_layout.py) maps unsupported behavior codes to **Other** (zero) on save.

For a 2.x tiled display with tag `28`, a single enclosure requires a bezel descriptor even when the four bezel sizes are zero. For example, a capability byte of `C0` with the five bytes `01 00 00 00 00` encodes that case. A capability byte of `80` alone leaves the required descriptor absent. When a display omits the descriptor, the multiplier and all four sizes must be zero. See DisplayID 2.0 Table 4-38 and DisplayID 2.1a Tables 4-41 and 4-44.

Bits 4 and 3 describe a configuration where more than one tile is driven but some tiles are idle. A two-tile grid has no such state. The checker accepts both otherwise reserved codes on 2 × 1 and 1 × 2 grids, then checks that the writer rejects those same codes on a 2 × 2 grid. Inspection preserves the original payload in each case.

## Type IX and fractional rates

[Table 4-21](https://vesa.box.com/v/VESADisplayID) assigns CVT 2.1 to Type IX RB2. At 1920 × 954 and 100 Hz exactly 46 blank lines are needed. The result is 2000 × 1000 at 200000 kHz. The legacy Type V implementation uses CVT 1.2, which adds one line at this boundary. DisplayID 1.3 §4.4.5 specifies a seven-byte Type V descriptor and assigns RB2. The rounding comparison uses the CVT formula and decoder behavior.

Bit 4 can add a 1000/1001 rate to Type IX. For standard CVT and RB1, the editor supplies the fractional target to the separate [CVT 1.2 formulas](https://glenwing.github.io/docs/VESA-CVT-1.2.pdf#page=20). Their line counts can change and their 250 kHz rounding can produce the same clock for both targets. For RB2 the totals stay fixed. Derive the fractional kHz clock by rounding down the product of the two totals and the integer rate divided by 1001. Scaling the already-rounded primary clock can lose a kHz. The inspector keeps both rates under one editable slot and checks each against the display limits. Generic DRM support for the primary timing does not establish support for its companion.

## Type X formula timings

[CTA-861-I Tables 113–114](https://www.scribd.com/document/800341552/ANSI-CTA-861-I-Errata-Updated) and the [CTA-861.7 changes to §7.5.17.3](https://studylib.net/doc/28165048/cta-861.7-final) on page 6 specify revision zero and one descriptor length per block. The offline comparison sends the same RB2 timing in three layouts. In a physical CTA extension and a CTA collection inside DisplayID, only the six- and seven-byte forms can establish timing support. A native DisplayID record can also carry eight bytes.

[DisplayID 2.1a §4.3.4, Tables 4-22 and 4-23](https://vesa.box.com/v/VESADisplayID) defines a common descriptor size for each Type X block. A native eight-byte descriptor can request the alternate 300 µs base in byte 7 bit 0 for CVT-RB2 or CVT-RB3. The interface must permit its use. CTA-861-I permits six and seven bytes only, so CTA RB2 uses 460 µs. Only RB3 uses byte 6 for blanking adjustments or byte 0 bit 3 for early vertical sync.

At 1920 × 1080 and 60 Hz, the native RB2 descriptor `02 7F 07 37 04 3B 00 01` requests 300 µs. Byte 0 bit 4 separately advertises the fractional rate on RB2. It controls horizontal blanking on RB3 and is reserved for standard CVT and RB1. The older Type IX uses that bit for fractional support on all three of its formulas. See the [clock calculations](../timing/README.md#type-x-reduced-blanking).

Table 4-23 on page 74 explicitly limits the upper refresh bits to seven-byte descriptors. The RB3 horizontal blanking delta has a check mark only in the seven-byte column. Page 75 marks the RB3 vertical blanking adjustment for both seven and eight bytes.

For eight-byte descriptors, the editor issues an advisory for rates above 256 Hz or a nonzero RB3 horizontal blanking delta. It still decodes both fields. The refresh calculation follows [edid-decode 1.32.0](sources.csv). In the [eight-byte RB3 example](timings.csv), an upper field of 1 and a low byte of 63 give 320 Hz after adding one. Reading the low byte alone would give 64 Hz.

## Adaptive-Sync

Table 4-51 defines six-byte operation descriptors. Bits 6–4 of the header give the number of extra bytes per descriptor. Only zero is defined for writers. Note b requires readers to accommodate different lengths. The editor reports a reserved length and can change a known field without moving or replacing the extra bytes. It refuses to insert another descriptor in that extended layout. A raw import that adds or changes an opaque tail can be kept in a draft. The offline check covers all seven reserved lengths with two distinct tails followed by another record.

Section 4.9 allows one Adaptive-Sync data block containing several descriptors. Each maximum needs a matching advertised CVT 2.1 RB3 nominal rate. For example, a 1920 × 1080 RB3 timing with a 274,657 kHz clock and totals of 2,000 × 1,144 supports the nominal 120 Hz maximum. The editor checks the full signal, including sync positions and polarities, so a detailed timing equivalent to Type X qualifies too. A different 120 Hz timing cannot establish that support by its rounded refresh alone.

Table 4-52 stores base values. The minimum byte can be zero. The ten-bit maximum field stores one less than the rate. For an advertised RB3 timing in the declared interval the editor calculates the minimum from the base timing. This list covers verified RB3 matches. Other compatible base timings are possible. A lower base limits operation to its own nominal rate. The descriptor’s upper tolerance is a separate calculation.

For a positive minimum `m` in Hz, horizontal total `H` in pixels and clock `P` in Hz, take `N = ceil(1001 × P / (1000 × m × H))` whole lines. The lower limit in Hz is `10000 × P / (10003 × N × H)`. A zero minimum leaves this calculation undefined. For an encoded maximum of `M` Hz, the upper tolerance is `M × 1.00035 × 1.0003`. The editor keeps these calculations separate from the original bytes and from actual driver or panel performance.

The [DisplayPort probe](../displayport/check.py) checks the two [DisplayID 2.1a](https://vesa.box.com/v/VESADisplayID) examples on pp.113–114. Both are 3840 × 2160 with 3920 total pixels per line and a minimum of 48 Hz.

| Nominal base | Clock | Lines at lower limit | Calculated minimum |
| ---: | ---: | ---: | ---: |
| 60 Hz | 522,798 kHz | 2782 | 47.924816 Hz |
| 120 Hz | 1,076,182 kHz | 5726 | 47.931172 Hz |

For a 48–120 Hz descriptor the upper tolerance is 120.0780126 Hz. Selecting the 60 Hz base does not give it a 120 Hz operating rate.

Normal export and activation reject a new or changed Adaptive-Sync maximum without a matching RB3 timing. They also reject removing the last matching timing while retaining the maximum. An unrelated edit can preserve an existing unmatched descriptor byte for byte. A private draft can hold an incomplete pairing. Activation also checks that the range stays within the original display profile, even when the matching timing exists.

The older 25h Dynamic Video Timing Range Limits block uses absolute rates for both fields, including zero (Table 4-24). Its maximum reaches 255 Hz in revision 0 and 1023 Hz in revision 1. In the variable refresh wizard, explicitly turning refresh control off removes the block. Bit 7 describes seamless changes with a fixed horizontal rate and varying vertical blanking. A clear bit does not disable the range. Revision 1 assigns the low two bits to the maximum rate. The remaining reserved bits can be preserved or cleared during repairs.

### Interface depth and restricted 4:2:0 modes

For embedded DisplayID, [2.0 E9, Table 3-1, pp. 82–84](https://app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/file/869992683659) requires block `26h` for all display use cases (`2h` through `8h`). [DisplayID 2.1a Table 3-1](https://vesa.box.com/v/VESADisplayID) requires it for those displays only when they support YCbCr 4:2:0. The editor applies the 2.1a rule and checks native DisplayID timings, physical CTA extensions and nested CTA collections for 4:2:0 support.

[DisplayID 2.1a Tables 4-26 through 4-29](https://vesa.box.com/v/VESADisplayID) define the interface flags in block 26h. Depth masks use six bits for RGB and 4:4:4 and five for 4:2:2 and 4:2:0. Audio flags run from bit 7 down to bit 5 for 32, 44.1 and 48 kHz. The Appendix A example uses 60h for the last two rates.

A zero 4:2:0 depth mask at offset `06h` leaves depth support unspecified. Table 4-26 directs the source to another declaration or an interface-specific rule. An effective CTA 4:2:0 list or map restricts the applicable timings. In that case the minimum pixel rate at offset `07h` must be zero. Removing the last restriction while keeping a 4:2:0 depth can broaden the interface claim.

Under §4.5.2 and Table 4-28, each step at `07h` represents 74.25 million pixels per second. The minimum is inclusive. EDID Wizard checks each native 4:2:0 timing against the interface data across the 2.x sections. Removing the last declared depth or raising the minimum can leave a previously supported signal without matching evidence. EDID Wizard blocks activation in that case. The file can still be exported.

For a Type X RB2 example, `92 07 07 FF 04 3B` advertises 1800 × 1280 at 60 Hz and its 1000/1001 companion. The totals are 1880 × 1317. The encoded timing produces clocks of 148,557 and 148,409 kHz. A minimum of `02h` (148,500 kHz) admits the first clock and excludes the second. The checker also verifies a Type VII timing exactly at the minimum.

Types VII, IX and X reserve stereo code 3 (Tables 4-18, 4-21 and 4-23). An existing entry with this code remains visible for diagnosis. It cannot establish support for a new timing or Adaptive-Sync range.

## Evidence and limits

For AR/VR headsets, Table 3-1 places records `2Ch` and `2Dh` in standalone DisplayID. Tables 4-53 and 4-54 specify 79 and 20 payload bytes respectively for revision 1. The parser preserves these bytes and reports incorrect lengths or deprecated revision 0. The checks cover both VR and AR use cases and retain an embedded transport warning even when the byte counts are correct. They do not interpret headset optics or layer parameters. [DisplayID 2.1a E1](https://app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/file/1731024033506) revises first-line metadata placement, display canting and layer conditions in Table 4-53. Its corrections leave those transport sizes intact. A header edit retains the three assigned first-line location codes and the adjacent layer flags.

The offline check compares an editor-accepted sequence of separate 1.2 and 2.0 sections with 32 variants. Each inserts one legacy-range tag before a valid Type VII timing in a 2.0 continuation. The check verifies the original bytes, the warning, the neighboring timing’s index and offset, and refusal of export and activation. Values `14` through `1F` use opaque test payloads. This checks the 2.x restriction without assigning those values a meaning in 1.x.

[Sources](sources.csv) and [rules](rules.csv) identify the evidence for each claim. A normative row is grounded in the named standard. An implementation row describes a reference program or an observed compatibility policy. Partial rows identify a narrower check, and unavailable rows name a document whose full clauses could not be verified publicly. These labels describe the evidence supporting a rule. They do not certify an entire edition.

The [tag index](tags.csv) distinguishes 39 generation-specific assignments. The [timing vectors](timings.csv) cover Types I through X, both legacy bitmaps, code families, revision flags and per-descriptor sizes. The checker also exercises all 256 combinations of the RB3 blanking fields and nested CTA records whose boundaries must stay inside the parent. Formula vectors use independently computed CVT results. The wide DMT vector checks the assigned pair `B3 00` against [VESA DMT Table 2-1](https://vesa.app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/file/93518546259#page=11). The 2.1a Type VIII size field alone does not settle the interpretation of every historical two-byte list.

The [VESA archive](https://app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/folder/34022136187) supplies 1.3 with E1, 2.0 with E9, 2.1 and 2.1a with E1. Compare the SHA-256 values in [sources.csv](sources.csv) against the public files. The 1.3, 1.3 E1 and original 2.0 files also match the [independent archive copy](https://archive.org/details/VESAPublicStandards). The 1.3 cover gives 5 July 2013 and its revision history gives 5 June. The earlier standalone 1.0, 1.1 and 1.2 texts and their corrections have not been verified. The `12h` header in 1.3 does not establish what each earlier edition said.

[DisplayID 2.0](https://app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/file/229853464160) dated 11 September 2017 describes standalone fixed and variable sections in §2. [Its E9 collection](https://app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/file/869992683659) records adoption of the fixed EDID extension mapping on 17 March 2019 (pages 21–25) and the mixed-generation order and priority rules on 10 May 2021 (pages 80–85). [DisplayID 2.1](https://app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/file/891206904463) dated 18 November 2021 incorporates those changes in §2.1. The [Adaptive-Sync CTS](https://vesa.org/wp-content/uploads/2023/05/Adaptive-Sync-Display-CTS-r1.1.pdf#page=19) independently dates both publications in Table 1-5. Structure `20h` alone cannot date an implementation. The editor still reads compact layouts, edition-number headers and matching first-section counts. It reports these compatibility cases separately from the current writer rules.

[Linux DRM](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_displayid.c.html) walks physical extensions and caches the first header’s version and use. [edid-decode 1.32.0](https://deb.debian.org/debian/pool/main/v/v4l-utils/v4l-utils_1.32.0.orig.tar.xz) checks a single version and a first-header count across the whole chain. Its diagnostics can differ from VESA §2.1 for current embedded sections. The tests separate that decoder assumption from the current writer rules. They do not establish that any particular GPU will expose a listed mode.

The historical reader comparison uses the [December 2020 decoder archive](https://deb.debian.org/debian/pool/main/e/edid-decode/edid-decode_0.1~git20201230.95d81c9.orig.tar.xz). Its handcrafted `blockmap-128.test` places one compact section with an aggregate count of 124 ahead of 124 short continuations. It postdates adoption of the 2019 mapping. Its existence supports a compatibility reader and supplies no authority for writing that layout. The two Linux readers run against the same bytes in memory. Neither is a complete display pipeline.

**Which timing did a desktop use?** In two separate RAM-only boots of Debian Linux 7.3.4 with Bochs DRM and Weston 10.0.1, 1280 × 720 was preferred in the base EDID. DisplayID 1.x and 2.x offered 1600 × 900 and 1920 × 1080 as preferred, with those two modes exchanged on the second boot. [DRM ranked by area](https://github.com/gregkh/linux/blob/7595a62d45ee1a2297eafa5f2ef5d0a45142d84d/drivers/gpu/drm/drm_modes.c#L1871-L1884) within the preferred set. In both boots the first Bochs register update showed 1920 × 1080. The active CRTC and Wayland output both showed 1920 × 1080 at 60 Hz. The physical dimensions remained the base 480 × 270 mm. This is a measured desktop choice for deliberately conflicting inputs. VESA’s priority rule for 2.0-capable sources remains separate.

The March 2022 version of edid-decode rejected both inputs. Its checks assume a single DisplayID chain and require interface features even for an embedded RGB-only display. DisplayID 2.1a §2.1 permits both generations and Table 3-1 requires embedded tag 26h when 4:2:0 is supported. The conflicting native timings and physical sizes are intentional. Neither input serves as a conformance example.

Native standalone DisplayID, AR/VR layer semantics, private vendor formats and physical DSC pass-through remain outside this embedded-format check. Unsupported metadata is kept as raw data. The [CTA evidence](../cta/README.md) describes the edition limits of the reverse transport, including CTA-861-J.

**Using an export on another system.** [Microsoft’s display guidance](https://learn.microsoft.com/en-us/windows-hardware/design/component-guidelines/display) describes how Windows 11 decides which descriptor to use. It checks for valid product identification first, valid display parameters and a Type VII native timing in the first mode block. For HDR it looks for colorimetry and transfer support in the DisplayID records. A nested CTA HDR declaration alone is insufficient. The [conversion example](../../tests/test_list_editor.py) can export a Type VII timing, a CTA collection and display parameters, with no product record at the start. These criteria describe Windows behavior. Windows 11 prefers a qualifying standalone descriptor, then a qualifying embedded one, then EDID. PnP identification is an exception. Windows 10 ignores embedded DisplayID 2.0. The Linux conversion preserves encodable information and does not invent the missing records.

## Comparisons with reported panels

The [panel cases](rules.csv) use the original 128-byte extensions of two embedded displays with a synthetic base. Both carry a Type VII timing and valid inner and outer checksums. Only the Samsung section includes the parameters block. The ChromiumOS cases exercise the converse problem, valid outer checksums with invalid inner sums.

In the paired LG 5B74 example the nine-byte topology and the container bytes match across two positions. A tag from the wrong generation still produces a warning. Review the loss of the last topology block before exporting a modified display.
