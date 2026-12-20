# Display timing references

Run the offline checks with Python 3.10 or later. The last argument names the directory containing `edid_wizard`.

```sh
python3 -I -B standards/timing/check.py .
```

[check.py](check.py) uses the standard library, synthetic descriptors and two independent numerical references. It returns a nonzero status on a mismatch. It does not read a display or change settings. [sources.csv](sources.csv) records the editions, URLs and available source digests. [rules.csv](rules.csv) links the individual checks and their limits to the relevant sections. A row marked `implementation` describes a particular generator or driver. Rows marked `partial` or `unavailable` identify the boundaries of the evidence.

## DMT 1.0 revision 13

[dmt.csv](dmt.csv) joins the code assignments in [VESA Table 2-1](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=10) to the independently tabulated clock and signal counts on [printed pages 18–105](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=18). The join uses the printed hexadecimal ID because page order differs from ID order. The checker compares all 88 entries, every possible two-byte reverse lookup, 49 assigned pairs and 28 CVT codes. It also regenerates the 21 standard CVT, 23 RB1 and two RB2 entries designated as formula timings. Blank code cells denote unassigned codes.

- Horizontal counts use pixels. Vertical counts use lines per frame. Start and end positions are absolute pulse edges. A positive sync is 1. Borders are per side and included in the distances between active video and the pulse. Only 04h and 05h have eight-unit borders on both axes.
- `field_hz` is the nominal field rate. The actual rate follows from the kHz clock multiplied by 1,000 and divided by both totals, doubled for interlace. [0Fh](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=32) has a 43 Hz frame label, 87 nominal fields per second and 817 lines including the extra frame line. The four-line field pulse occupies eight lines in the frame. Its vertical front porch is zero.
- `aspect` uses the signal family where the raster approximates a standard ratio, including 848, 1360 and 1366 pixels at nominal 16∶9. The 4096 × 2160 entries use 256∶135. `rb` means reduced blanking. It does not establish a CVT formula. [53h](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=71), [54h](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=98) and [56h](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=60) illustrate the distinction.

### Published conflicts

| Entry | Evidence and decision |
| --- | --- |
| 31h and 3Ch | Table 2-1 and the individual [1440 × 900](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=69) and [1680 × 1050](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=81) entries print `C11868` and `0C2868`. Their final byte prefers 85 Hz while advertising support for 60 Hz alone. Under [E-EDID A2 Table 3.35, notes 6–7](https://glenwing.github.io/docs/VESA-EEDID-A2.pdf#page=47), an 85 Hz only F8 record requires `62`. The reference preserves the printed bytes in `table_cvt_hex` and checks `C11862` and `0C2862` in `f8_hex`. |
| 54h | The [summary](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=9) gives 156.750 MHz. The [detail](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=98) specifies 162.000 MHz for 2250 × 1200 totals, yielding exactly 60 Hz. The detail agrees with both external tables. |
| 52h | The [VESA page](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=89) specifies two positive syncs. [Linux v6.16 drm_dmt_modes](https://raw.githubusercontent.com/torvalds/linux/v6.16/drivers/gpu/drm/drm_edid.c) uses two negative syncs here. The checker verifies the Linux result only in driver emulation. |

The [v4l-utils 1.32.0 source archive](https://ftp.debian.org/debian/pool/main/v/v4l-utils/v4l-utils_1.32.0.orig.tar.xz) provides a separate comparison. In `utils/edid-decode/parse-base-block.cpp`, 11h has `614C` where DMT gives `614A`, and the two printed `68` endings recur. The 43h vertical total is 1473 there and 1474 on [page 88](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=88). For 4Bh the pulse edges and total are 1442, 1445, 1523 there and 1443, 1447, 1525 on [page 97](https://glenwing.github.io/docs/VESA-DMT-1.13.pdf#page=97). The numerical reference follows the detailed VESA pages.

## Calculated timings

[formulas.csv](formulas.csv) contains 56 separately calculated vectors, including exact fractions and integer rounding boundaries. Columns use the same pulse convention as the DMT data. The application accepts full-frame active dimensions and fields per second. A legacy interlaced calculation uses half the active lines per field and allows a half-line in the field total. [E-EDID A2 §3.10.2](https://glenwing.github.io/docs/VESA-EEDID-A2.pdf#page=62) packs field counts and a 10 kHz clock in a detailed timing. A generated timing can exceed a descriptor's field limits or a device's operating range.

### Version selection

[VESA's public catalogue](https://vesa.org/vesa-standards/) lists CVT 1.2. Its [2023 workshop, slide 48](https://vesa.org/wp-content/uploads/2023/11/VESA-October-2023-Seoul-Workshop-Presentations.pdf#page=48) links the [publisher's CVT directory](https://vesa.app.box.com/s/o5m4tqtyt1b1qx0138ridi6lb4gq5ch6). The written equations determine the numerical vectors. The workbooks provide additional comparisons.

| Path | Geometry and clock convention |
| --- | --- |
| [GTF 1.1 §§7.2–7.3](https://glenwing.github.io/docs/VESA-GTF-1.1.pdf#page=21) | Round horizontal active to the nearest eight and combined sync plus back porch to the nearest line. After rounding, recalculate the line period. Use the default curve with slope 300 and offset 30, blanking rounded to 16 pixels and sync rounded to eight. The application rounds the resulting clock to kHz. |
| [CVT 1.2 §§3.4, 5.2–5.5](https://vesa.app.box.com/s/o5m4tqtyt1b1qx0138ridi6lb4gq5ch6/file/93518784646) | Standard blanking floors width to eight pixels and uses the estimated period with 550 µs reserved for sync and back porch. The horizontal blanking duty has a 20% floor. Standard and RB1 clocks round down to 250 kHz. RB1 has 160 pixels of horizontal blanking. |
| Legacy RB2 | Width precision is one pixel and horizontal blanking is 80. Both legacy RB versions take the first integer line count strictly above the 460 µs estimate. RB2 rounds down to 1 kHz and optionally scales only the clock by 1000/1001. For 4096 × 2160, nominal 60 with this option yields 556188 kHz, while literal 59.94 yields 556187 kHz. |
| [CVT 2.0](https://vesa.app.box.com/s/o5m4tqtyt1b1qx0138ridi6lb4gq5ch6/file/869013077370) and [2.1 §§2.3–2.4, 4.2](https://vesa.app.box.com/s/o5m4tqtyt1b1qx0138ridi6lb4gq5ch6/file/1405504624207) | Native Type IX RB2 and Type X RB2 and RB3 use progressive counts. The written calculation rounds up the estimated blank lines, leaving exact integers intact. This differs from the earlier floor-plus-one expression. At 1920 × 1080 and 1000 Hz, Type X RB2 has 2000 total lines and direct CVT 1.2 RB2 has 2001. |

The 1.2 constants in Tables 5-2 and 5-4 mention six lines. Sections 3.4.1(6) and 3.4.2(7) specifically prescribe a seven-line minimum for standard CVT and RB1. [Errata E2, revised Table 5-4](https://vesa.app.box.com/s/o5m4tqtyt1b1qx0138ridi6lb4gq5ch6/file/835868677851) changes RB1 to seven. The legacy sheets in both VESA generators use seven as a lower bound, consistent with the longer porches on individual DMT pages. RB2 retains six. [CRU 1.5.3](https://www.monitortests.com/forum/Thread-Custom-Resolution-Utility-CRU) uses six for its target-refresh profiles. The checks preserve their separate width and clock behavior.

### Type X reduced blanking

RB2 preserves single-pixel widths and adds 80 horizontal blank pixels. Use 460 µs or, where the interface allows, 300 µs. There are no further adjustments to these minima. Use the nominal rate and round the clock down to whole kHz. For 1920 × 1080 at 60 Hz, 460 µs gives 2000 × 1111 at 133320 kHz. At 300 µs the result is 2000 × 1100 at 132000 kHz. The fractional-rate flag advertises an additional 1000/1001 rate without changing the nominal result.

The [Unigraf DisplayPort test guide](https://www.unigraf.fi/app/uploads/2023/04/DP-CTS-Tool-Options-for-Unigraf-UCD-500-1.pdf#page=29) lists separate tests for blanking and the alternate minimum in byte 7 of an eight-byte descriptor. The index identifies the field. It does not establish that an interface permits 300 µs.

### RB3 calculation

[CVT 2.1 §4.2](https://vesa.app.box.com/s/o5m4tqtyt1b1qx0138ridi6lb4gq5ch6/file/1405504624207) increases the nominal rate by 350 ppm before computing either the period or the clock. The direct calculator truncates width to eight pixels. A Type X RB3 descriptor must already specify an aligned width. Horizontal blanking ranges from 80 through 200 in steps of eight. It includes an eight-pixel front porch and a 32-pixel pulse.

1. Subtract the base minimum of 460 µs or 300 µs from the adjusted frame period. Divide by the active height for the estimated line period.
2. Round the requested interval divided by this estimate upward to whole lines. Keep at least 15 blank lines. Use eight sync lines and six back lines by default. Early sync uses half the initial whole-line count rounded down, limited to leave at least one front line.
3. Multiply both totals by the adjusted refresh and round up to whole kHz. The nominal 60 Hz example in the [2.0 generator](https://vesa.app.box.com/s/o5m4tqtyt1b1qx0138ridi6lb4gq5ch6/file/1161581097988) gives 2000 × 1111 totals and 133367 kHz, approximately 60.021 Hz. An actual-rate cap of 60 Hz therefore excludes that timing.

The [2.1 generator](https://vesa.app.box.com/s/o5m4tqtyt1b1qx0138ridi6lb4gq5ch6/file/1419785128063) and written equations differ on extended blanking. In worksheet `CVTv2.1`, U32 subtracts the full requested interval from U77, including its extension. For 3840 × 2160 at 240 Hz, 80 blank pixels and 565 µs, the workbook gives 2499 lines and 2351883 kHz. The written steps 4–7 subtract the 460 µs base first and apply 565 µs only when calculating the required lines. The `extended21` vector consequently has 2490 lines and 2343412 kHz.

[CTA-861-I Tables 113–118](https://www.scribd.com/document/800341552/ANSI-CTA-861-I-Errata-Updated) define six- and seven-byte Type X timings in CTA. The [June 2024 amendment](../cta/README.md#displayid-type-x-in-cta) retains the CTA CVT 2.0 rules for RB2 and RB3. The high horizontal group in Table 115 maps deltas 5, 6 and 7 to 200, 152 and 144 pixels. The explicit mapping resolves the missing equality case in Table 117. For RB3, the ordinary vertical range is 460–705 µs in 35 µs steps. [DisplayID 2.1a Table 4-23](https://vesa.box.com/v/VESADisplayID) defines the alternate base in byte 7. For RB3, the increments in byte 6 then cover 300–440 µs in 20 µs steps. The checker exercises every horizontal code, both vertical groups and both sync positions, for 512 combinations. CTA rejects the alternate group.

### Scope

- [Realtek's DP 2.1a design notes, slide 166](https://vesa.org/wp-content/uploads/2024/10/VESA-Taipei-Workshop_October-2024.pdf#page=166) describe the usual 460 µs minimum and a 300 µs minimum with Adaptive-Sync. The slide warns that a scaler may be unable to shorten blanking for a panel. An Adaptive-Sync flag alone cannot establish that a particular link accepts the shorter interval.
- CVT 2.1 §§2.3–2.4 make the alternate minimum conditional on interface support. The formula check cannot verify DisplayPort permissions. For activation, EDID-Wizard requires a matching signal in the original display data. Check the calculated blanking as well as the request. For example, at 1920 × 1080, 240 Hz, 80 horizontal blank pixels and 705 µs requested, the written RB3 calculation gives about 667.210 µs on the wire. [Linux's panel properties](https://www.kernel.org/doc/html/v6.12/gpu/drm-kms.html) describe multi-stream operation and pixel overlap separately. A single-stream calculation cannot establish panel transport support.
- The vectors cover vertical-rate calculations without margins. GTF horizontal-rate and pixel-clock input procedures are outside that API. The [secondary GTF curve](https://glenwing.github.io/docs/VESA-GTF-1.1.pdf#page=18) is exercised through [EDID Table 3.27](https://glenwing.github.io/docs/VESA-EEDID-A2.pdf#page=41) and [Linux's integer calculation](https://raw.githubusercontent.com/torvalds/linux/v6.16/drivers/gpu/drm/drm_modes.c), on both sides of the breakpoint. Arbitrary calculator inputs do not establish that a monitor advertises those rates.
