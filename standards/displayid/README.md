# DisplayID in EDID

The [VESA DisplayID 2.1a standard](https://vesa.box.com/v/VESADisplayID) dated 18 March 2024 is the primary source for the current 2.x rules. The [UEFI registry](https://uefi.org/PNP_ACPI_Registry) and the [VESA FAQ](https://vesa.org/faqs/) both identify this edition. The [edition catalogue](https://android.googlesource.com/platform/external/libdisplay-info/+/refs/heads/upstream-main/README.md) distinguishes 1.3, 2.0, 2.1 and 2.1a. This review used public material and the supplied CRU reference. No standards document, decoder source or private monitor bytes are included.

Run the offline checks from a checkout or release tree with Python 3.10 or newer. Point the last argument at the directory containing `edid_wizard`.

```sh
python3 -I -B standards/displayid/check.py .
```

The checker uses only the Python standard library and the selected application source. It constructs synthetic EDIDs, independently calculates both checksums and compares decoded modes to fixed values. It never contacts a display, driver, running service or network.

## What a writer needs to get right

- DisplayID 1.3 uses structure byte `12` in hex. DisplayID 2.1a still uses `20`. Data blocks inside the structure have separate revisions. The current publication distinguishes the native format from a DisplayID section embedded in a 128-byte EDID extension.
- In the [v4l-utils 1.32.0 decoder](sources.csv), legacy tags `02`, `06`, `0e` and `10` expect revision 1. That decoder reads revision 0 with a warning. Type IV examples use `01`, `41` and `81` for DMT, CTA and HDMI. This is an implementation comparison.
- New sections use 121 bytes including fill, an internal checksum at offset 126 and `90` in hex at offset 127. Each embedded 2.x extension count is zero. The first 2.x section carries the primary use case. Later ones clear it. A new generic display uses 2. CRU 1.5.3 writes both versions and fixed sizes this way but clears the use case too.
- When both generations are present, CTA comes first, followed by 1.x and then 2.x. The [VESA workshop example](https://www.vesa.org/wp-content/uploads/2023/11/VESA-October-2023-Seoul-Workshop-Presentations.pdf#page=46) shows this order for an Adaptive-Sync display. Editing the chain keeps each generation’s first header independent and recalculates the physical map. A new CTA can therefore land before the previous last extension. Read back the physical list before addressing a subsequent edit by block number.
- DisplayID 2.1a Table 3-1 on page 33 reserves tags `00` through `1F` in hex for legacy structures. A 2.x section containing any of these tags needs repair before normal export or activation. Inspection preserves each record and its physical position, including any timings a Linux driver might see. Section 4.3.1 on page 58 compares the Type I and VII clock fields in descriptor bytes 0–2. It gives the Type VII unit only.
- DisplayID 2.1a §4.13, Table 4-58 defines the embedded CTA collection (`81h`). [edid-decode](https://android.googlesource.com/platform/external/edid-decode/+/9e5323dfc606646b2c5a179562f587c1ac14761d/parse-displayid-block.cpp#1339) expects revision zero and no flags. [Linux](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_edid.c.html#5110) scans these records by tag. The editor shows the bounded CTA data even with a nonzero revision or reserved flags and prevents field edits inside that collection. Offline drafts may retain it. Export and activation allow inherited bytes, removal or repair, and reject new, changed or duplicated unsupported collections.
- In a CTA Type VII block, `T7IL` must be zero ([CTA-861-I §7.5.17.1 p. 162](../cta/sources.csv)). A field edit cannot silently switch an imported interlaced timing to progressive scan. Use **Record… → Edit raw bytes** to repair the entire timing. This restriction also applies inside an embedded CTA collection. Native DisplayID Type VII keeps its own scan bit.
- The [legacy checks](#legacy-decoder-advice) compare the initial 1.x product type and preferred timing flags with an independent decoder. They preserve the original bytes.
- The first 2.x timing has priority. Bit 7 of the Type VII timing options marks preference in revisions 0 and 1. Revision 2 uses the same position for 4:2:0. A 2.x display declares its parameters and at least one Type VII timing. Incomplete drafts can carry observations while the author is building them. The prior 1.x data blocks are optional in an EDID extension.
- When present, product identification goes first in the initial 2.x section. A 2.x display with a non-VESA vendor block or tiled topology needs this record even when the dependent block is in a continuation. A 1.x identity cannot supply it. Export and activation reject new or additional violations. A draft can retain them during repair.
- DisplayID 2.x product names are ASCII. The week field permits 1 through 52, zero for unknown, or 255 to mark a model year. A declared year ranges from 2015 to 2255. Section 4.1.4 describes zero as the unused year even though Table 4-5 groups zero with reserved values. The reader represents an unused year as absent. A model-year tag needs a declared year. The [identity checks](../identity/check.py) also cover the alternative CTA carrier and the base manufacturer identifier.

## Legacy decoder advice

[DisplayPort 1.2, Table 13-4](https://glenwing.github.io/docs/DP-1.2.pdf#page=501) also records part of the earlier DisplayID 1.1 layout. In a Type I or Type II timing, the preference flag is independent of the two stereo bits in the fourth byte. The offline check varies both fields. The reserved stereo value can be inspected but cannot establish support for a mode. The table on this public mirror provides a cross-check for those fields only.

For structure `12h`, [Linux DRM](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_displayid_internal.h.html#73) and [libdisplay-info](https://emersion.pages.freedesktop.org/libdisplay-info/libdisplay-info/displayid.h.html) call product type zero an **extension section**. This describes the DisplayID header. The separate Product Identification record contains manufacturer and model information. [Linux reads the first section as the base](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_displayid.c.html#157). A zero in that position draws an edid-decode compatibility notice. The same zero is expected in a continuation.

[edid-decode in v4l-utils 1.32.0](sources.csv) checks the preferred timing list separately from the base EDID. EDID Wizard reports an empty preference list when an intact 1.x chain contains a decoded timing that can express a preference. A mark anywhere in that chain satisfies the check. Types I, II, III, V and VI carry the flag. Type IV codes, bitmaps and nested CTA entries alone cannot set it. The editor skips this comparison for mixed generations, inconsistent headers, unreadable sections or section parser warnings. An unrelated issue can still require a separate repair.

[Linux uses Type I bit 7 for preference](https://linux.googlesource.com/linux/kernel/git/torvalds/linux/+/8de994c733c0674466056c8aa8530143ea0e5a96). The Type VII revision 2 change to 4:2:0 does not affect legacy timings. These two 1.x notices describe decoder behavior. The public evidence does not establish a violation of the original embedded 1.x requirements. Neither notice changes the saved bytes or independently blocks export or activation. Set product type or preference only when the intended display information is known.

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

[DisplayID 2.1a §4.3.1, Table 4-17](https://vesa.box.com/v/VESADisplayID) defines the DSC pass-through flag in bit 3 of the Type VII block’s revision and flags byte for revisions 1 and 2. The editor accepts `09h` and `0Ah` in native DisplayID. Its CTA parser accepts `02h` and rejects `0Ah` in the CTA wrapper.

For DisplayPort, [Appendix B, Table B-1](https://vesa.box.com/v/VESADisplayID) supplies the compression target. The [DisplayPort check](../displayport/check.py) pairs the timing with a target in another section and checks for missing or conflicting targets. [Linux DRM](https://codebrowser.dev/linux/linux/include/drm/display/drm_dp.h.html#244) separately identifies receiver support for DSC decoding and pass-through in bits 0 and 1 of DPCD address `060h`. The file check cannot establish either capability. See [what Linux reads from the receiver](../displayport/README.md#what-linux-reads-from-the-receiver).

## Stereo and tiled displays

For checked export, use a tile serial number from 1 through 4294967295. The [CRU 1.5.3 fields](../../STANDARDS.md#cru-tile-entry) allow a blank serial for an offline draft. A blank writes zero. [libdisplay-info 0.4.0](https://sources.debian.org/src/libdisplay-info/0.4.0-1/displayid.c#L517) reads that legacy value, while [edid-decode 1.32.0](https://sources.debian.org/src/v4l-utils/1.32.0-5/utils/edid-decode/parse-displayid-block.cpp#L1085) rejects zero in both generations. Checked export follows the latter for compatibility. This is a decoder policy. See the [identity checks](../../tests/test_displayid_records.py) and the [Linux selection rules](../linux/README.md#which-tile-linux-sees).

[DisplayID 2.1a Table 3-1](https://vesa.box.com/v/VESADisplayID) requires a stereo interface record when a native timing explicitly advertises stereo. The record can be in a continuation of the same generation. A CTA collection inside DisplayID keeps its own timing rules.

The two timing bits distinguish mono, always stereo and a choice between the two. For installation, EDID Wizard compares the requested format with the original display at the specific signal, including any fractional companion. A wide refresh range cannot supply that evidence. The all-timings selector in Table 4-31 also affects Type VIII. For either selector that carries timing codes, the checker resolves each DMT, CTA or HDMI code against its table. It compares the clock, horizontal and vertical totals, sync positions and polarities. An unrelated code cannot supply a missing method. A stereo-only signal also needs independent evidence before the editor can activate it in mono.

The same signal inventory carries DisplayID 4:2:0 and DSC pass-through flags. One descriptor cannot grant these features to another clock. The checks ignore reserved stereo entries as evidence and examine both the nominal and fractional rates.

The 2.x stereo record with tag `27` uses a different parameter layout for each method. The [offline checks](check.py) exercise the seven defined method codes with all four timing selectors from Table 4-31. They check the parameter sizes and values in Tables 4-33 through 4-39. The connector also matters. A VESA standard stereoscopic connector requires sequential polarity zero. The record alone cannot identify that connector.

The tiled display topology block maps each video stream to a tile and gives its position in the grid. [VESA’s 2016 presentation, slide 10](https://www.vesa.org/wp-content/uploads/2016/06/Display-Summit-USA-2016-AMD-VESA-SAH_Final_r1.pdf#page=10) shows a dual-cable DisplayPort example.

For legacy tag `12h`, [libdisplay-info](https://emersion.pages.freedesktop.org/libdisplay-info/libdisplay-info/displayid.h.html) points to DisplayID 1.3 §4.14. Its [decoder](https://sources.debian.org/src/libdisplay-info/0.4.0-1/displayid.c#L440) flags capability bit 5, single-tile codes above 3, partial-tile codes above 1 and bezel sizes without a multiplier. The standard DisplayID editor warns and preserves inherited codes during unrelated edits. The CRU editor maps unsupported behavior codes to **Other** (zero) on save. [Tile comparisons](../../tests/test_cru_tile_layout.py) cover both forms, including the one-based CRU positions and raw vendor bytes. This is implementation evidence. A legacy single enclosure can still omit the bezel descriptor.

For a 2.x tiled display with tag `28`, a single enclosure requires a bezel descriptor even when the four bezel sizes are zero. For example, a capability byte of `C0` with the five bytes `01 00 00 00 00` encodes that case. A capability byte of `80` alone leaves the required descriptor absent. When a display omits the descriptor, the multiplier and all four sizes must be zero. See Tables 4-41 and 4-44.

Bits 4 and 3 describe a configuration where more than one tile is driven but some tiles are idle. A two-tile grid has no such state. The checker accepts both otherwise reserved codes on 2 × 1 and 1 × 2 grids, then checks that the writer rejects those same codes on a 2 × 2 grid. Inspection preserves the original payload in each case.

## Type IX and fractional rates

[Table 4-21](https://vesa.box.com/v/VESADisplayID) assigns CVT 2.1 to Type IX RB2. At 1920 × 954 and 100 Hz exactly 46 blank lines are needed. The result is 2000 × 1000 at 200000 kHz. The legacy Type V implementation uses CVT 1.2, which adds one line at this boundary. Public decoder behavior is the available evidence for Type V.

Bit 4 can add a 1000/1001 rate to Type IX. For standard CVT and RB1, the editor supplies the fractional target to the separate [CVT 1.2 formulas](https://glenwing.github.io/docs/VESA-CVT-1.2.pdf#page=20). Their line counts can change and their 250 kHz rounding can produce the same clock for both targets. For RB2 the totals stay fixed. Derive the fractional kHz clock by rounding down the product of the two totals and the integer rate divided by 1001. Scaling the already-rounded primary clock can lose a kHz. The inspector keeps both rates under one editable slot and checks each against the display limits. Generic DRM support for the primary timing does not establish support for its companion.

## Type X formula timings

[DisplayID 2.1a §4.3.4, Tables 4-22 and 4-23](https://vesa.box.com/v/VESADisplayID) defines a common descriptor size for each Type X block. A native eight-byte descriptor can request the alternate 300 µs base in byte 7 bit 0 for CVT-RB2 or CVT-RB3. The interface must permit its use. CTA-861-I permits six and seven bytes only, so CTA RB2 uses 460 µs. Only RB3 uses byte 6 for blanking adjustments or byte 0 bit 3 for early vertical sync.

At 1920 × 1080 and 60 Hz, the native RB2 descriptor `02 7F 07 37 04 3B 00 01` requests 300 µs. Byte 0 bit 4 separately advertises the fractional rate on RB2. It controls horizontal blanking on RB3 and is reserved for standard CVT and RB1. The older Type IX uses that bit for fractional support on all three of its formulas. See the [clock calculations](../timing/README.md#type-x-reduced-blanking).

The revision text calls out the seven-byte form for the upper refresh bits. The eight-byte layout retains those positions. The editor follows [edid-decode 1.32.0](sources.csv) in both longer forms. For the eight-byte RB3 example in [timings.csv](timings.csv), the low byte is 63 and the upper field is 1. Adding one to the stored value gives 320 Hz. The alternative of reading only the low byte would give 64 Hz. Treat rates above 256 Hz in the eight-byte form as an implementation interpretation pending clarification.

## Adaptive-Sync

Section 4.9 allows one Adaptive-Sync data block containing several descriptors. Each maximum needs a matching advertised CVT 2.1 RB3 nominal rate. For example, a 1920 × 1080 RB3 timing with a 274,657 kHz clock and totals of 2,000 × 1,144 supports the nominal 120 Hz maximum. The editor checks the full signal, including sync positions and polarities, so a detailed timing equivalent to Type X qualifies too. A different 120 Hz timing cannot establish that support by its rounded refresh alone.

Table 4-52 stores base values. The minimum byte can be zero. The ten-bit maximum field stores one less than the rate. The nominal values are separate from the measured refresh and the standard’s tolerance calculations. For instance, its upper allowance for 120 Hz is about 120.078 Hz. The editor makes no claim of device certification or physical operation at these limits.

Normal export and activation reject a new or changed Adaptive-Sync maximum without a matching RB3 timing. They also reject removing the last matching timing while retaining the maximum. An unrelated edit can preserve an existing unmatched descriptor byte for byte. A private draft can hold an incomplete pairing. Activation also checks that the range stays within the original display profile, even when the matching timing exists.

The older 25h Dynamic Video Timing Range Limits block uses absolute rates for both fields, including zero (Table 4-24). Its maximum reaches 255 Hz in revision 0 and 1023 Hz in revision 1. In the variable refresh wizard, explicitly turning refresh control off removes the block. Bit 7 describes seamless changes with a fixed horizontal rate and varying vertical blanking. A clear bit does not disable the range. Revision 1 assigns the low two bits to the maximum rate. The remaining reserved bits can be preserved or cleared during repairs.

### Interface depth and restricted 4:2:0 modes

[DisplayID 2.1a Tables 4-26 through 4-29](https://vesa.box.com/v/VESADisplayID) define the interface flags in block 26h. Depth masks use six bits for RGB and 4:4:4 and five for 4:2:2 and 4:2:0. Audio flags run from bit 7 down to bit 5 for 32, 44.1 and 48 kHz. The Appendix A example uses 60h for the last two rates.

A zero 4:2:0 depth mask at offset `06h` leaves depth support unspecified. Table 4-26 directs the source to another declaration or an interface-specific rule. An effective CTA 4:2:0 list or map restricts the applicable timings. In that case the minimum pixel rate at offset `07h` must be zero. Removing the last restriction while keeping a 4:2:0 depth can broaden the interface claim.

Under §4.5.2 and Table 4-28, each step at `07h` represents 74.25 million pixels per second. The minimum is inclusive. EDID Wizard checks each native 4:2:0 timing against the interface data across the 2.x sections. Removing the last declared depth or raising the minimum can leave a previously supported signal without matching evidence. EDID Wizard blocks activation in that case. The file can still be exported.

For a Type X RB2 example, `92 07 07 FF 04 3B` advertises 1800 × 1280 at 60 Hz and its 1000/1001 companion. The totals are 1880 × 1317. The encoded timing produces clocks of 148,557 and 148,409 kHz. A minimum of `02h` (148,500 kHz) admits the first clock and excludes the second. The checker also verifies a Type VII timing exactly at the minimum.

Types VII, IX and X reserve stereo code 3 (Tables 4-18, 4-21 and 4-23). An existing entry with this code remains visible for diagnosis. It cannot establish support for a new timing or Adaptive-Sync range.

## Evidence and limits

The offline check compares a valid chain of separate 1.2 and 2.0 sections with 32 variants. Each inserts one legacy-range tag before a valid Type VII timing in a 2.0 continuation. The check verifies the original bytes, the warning, the neighboring timing’s index and offset, and refusal of export and activation. Values `14` through `1F` use opaque test payloads. This checks the 2.x restriction without assigning those values a meaning in 1.x.

[Sources](sources.csv) and [rules](rules.csv) identify the evidence for each claim. A normative row is grounded in the named standard. An implementation row describes a reference program or an observed compatibility policy. Partial rows identify a narrower check, and unavailable rows name a document whose full clauses could not be verified publicly. These labels describe the evidence supporting a rule. They do not certify an entire edition.

The [tag index](tags.csv) distinguishes 39 generation-specific assignments. The [timing vectors](timings.csv) cover Types I through X, both legacy bitmaps, code families, revision flags and per-descriptor sizes. The checker also exercises all 256 combinations of the RB3 blanking fields and nested CTA records whose boundaries must stay inside the parent. Formula vectors use independently computed CVT results. The wide DMT vector checks the assigned pair `B3 00` against [VESA DMT Table 2-1](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=11). The 2.1a Type VIII size field alone does not settle the interpretation of every historical two-byte list.

The [VESA 1.3](https://vesa.org/featured-articles/vesa-refreshes-displayid-standard-to-support-higher-resolutions-and-tiled-displays/) and [2.0](https://vesa.org/featured-articles/vesa-rolls-out-displayid-version-2-0-standard-to-optimize-plug-and-play-connectivity-for-leading-edge-displays/) announcements establish the release history. Full historical clause sets were unavailable. The 2.1a revision history dates the coexistence changes to 2.1. Legacy mode checks use public decoder behavior and original arithmetic examples. The editor keeps previously accepted short layouts, edition-number headers and matching first-section aggregate counts readable. Unrelated edits preserve their bytes.

[Linux DRM](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_displayid.c.html) walks physical extensions and caches the first header’s version and use. [edid-decode 1.32.0](https://deb.debian.org/debian/pool/main/v/v4l-utils/v4l-utils_1.32.0.orig.tar.xz) checks a single version and a first-header count across the whole chain. Its diagnostics can differ from VESA §2.1 for current embedded sections. The tests separate that decoder assumption from the current writer rules. They do not establish that any particular GPU will expose a listed mode.

Native standalone DisplayID, AR/VR layer semantics, private vendor formats, physical DSC pass-through and host timing choice remain outside this embedded-format check. Unsupported metadata is kept as raw data. The [CTA evidence](../cta/README.md) describes the edition limits of the reverse transport, including CTA-861-J.

**Using an export on another system.** [Microsoft’s display guidance](https://learn.microsoft.com/en-us/windows-hardware/design/component-guidelines/display) describes how Windows 11 decides which descriptor to use. It checks for valid product identification first, valid display parameters and a Type VII native timing in the first mode block. For HDR it looks for colorimetry and transfer support in the DisplayID records. A nested CTA HDR declaration alone is insufficient. These criteria describe Windows behavior. The Linux conversion preserves encodable information and does not invent the missing records.
