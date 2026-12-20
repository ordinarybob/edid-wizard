# Color and HDR evidence

Initial review on 2026-12-16. The [source table](sources.csv) records editions, access and external decoder hashes. The [rule table](rules.csv) maps individual findings to the implementation and [offline probes](check.py).

A normative row rests on an identified provision in visible standards text. Implementation rows use independent software as corroboration. Partial rows describe a narrower check, an interpretation or an explicit ambiguity. Unavailable rows identify publications whose full provisions were unavailable.

## Run the checks

Run from the source root. To test another checkout, replace the final dot with the directory containing the application package.

```sh
python3 -I -B standards/color/check.py .
```

The script takes the same source-directory argument for a staged tree. It uses only the supplied application and the Python standard library. It constructs synthetic records in memory, calculates checksums independently and checks complete edited bytes. It does not read or change a connected display.

## What the numbers mean

- [Chromaticity vectors](chromaticity.csv) contain eight reference sets of red, green, blue and white xy coordinates. The probes round exact rational fractions independently to the EDID 10-bit and DisplayID 12-bit grids. They check the split low bits and the packed little-endian pairs. DisplayID takes exact grid inputs. Its u′v′ selector changes the coordinate basis without converting numbers.
- [CTA luminance vectors](luminance.csv) give complete static HDR records including their header. A dash means no calculable value. A missing slot and a zero slot have different byte layouts. An average can be supplied independently. An explicit minimum in cd/m² needs a positive reference peak. The checker decodes all 255 nonzero codes using repeated square roots and compares physical edits against the wire values. For example, peak 800 and minimum 0.32 without an average give `e6 06 04 01 80 00 33`.
- [PQ vectors](pq.csv) use 12-bit full-range codes divided by 4095. The 15 reference luminances were calculated with 75-digit decimal arithmetic. The probe checks their inverse, strict monotonicity over all 4096 inputs and the absolute endpoints. It allows relative error of 2 × 10⁻¹² and absolute error of 10⁻¹⁸ cd/m². This tests the shared PQ helper independently of any vendor payload. No PQ conversion is applied to the three CTA brightness codes.

## Interpreting declarations

[BT.709](https://www.itu.int/rec/R-REC-BT.709/en) and [sRGB](https://registry.color.org/rgb-registry/srgb) share primaries and D65. [BT.2020](https://www.itu.int/rec/R-REC-BT.2020/en) and [BT.2100](https://www.itu.int/rec/R-REC-BT.2100/en) also agree on their own coordinates. Matching coordinates alone do not establish a transfer function. The [ICC interpretation](https://registry.color.org/rgb-registry/files/sRGB.pdf) describes the piecewise sRGB response. The editor follows edid-decode's 2.20 convention for an explicit base sRGB declaration. The EDID feature note itself requires matching chromaticities.

The [public IEC preview](https://assets.vde-verlag.de/iec-normen/preview-pdf/info_iec61966-2-1%7Bed1.0%7Db.pdf#page=15) includes the scope of the 1999 sRGB edition and its dated reference to BT.709-3. It ends before the encoding definitions. The EDID byte checks use the separately cited display and color references.

IEC [Amendment 1 (2003)](https://webstore.iec.ch/en/publication/6168) defines sYCC. Its [public preview of Annex F](https://cdn.standards.iteh.ai/samples/35883/64e30e67f5b64b08abf25f36106376b2/IEC-61966-2-1-Amd-1-2003.pdf#page=4) gives the sRGB transfer breakpoints used in that transformation. Equations F.4–F.6 use a magnitude of 0.04045 for decoding and F.9–F.11 use 0.0031308 for encoding. The editor handles the advertised signal flags. It does not process pixels.

IEC [Corrigendum 1 (2014)](https://webstore.iec.ch/en/publication/6170) removes a reference from clause 2 and clarifies viewing conditions in informative Annex E. The [public correction text](https://cdn.standards.iteh.ai/samples/21714/b6806397316e4a4dbde69fe72cd80bbd/IEC-61966-2-1-1999-COR1-2014.pdf#page=1) leaves the sRGB color coordinates unchanged.

[SMPTE ST 2113](https://pub.smpte.org/latest/st2113/st2113-2018.pdf) defines P3D65, P3D60 and P3DCI. CTA's historical `dci_p3` key covers P3D65 and P3DCI together. DisplayID's DCI-P3 input is separate. [Display P3](https://registry.color.org/rgb-registry/displayp3) uses the P3D65 chromaticities and has its own encoding definition. An advertised input flag cannot measure panel gamut.

The tests distinguish traditional SDR and HDR, PQ and HLG. They check the ICtCp dependency against the first effective static HDR declaration in physical and embedded CTA collections. Inherited reserved bits survive unrelated edits. A duplicate record cannot grant a new effective hardware capability when records change order. A valid offline declaration can still exceed what the original device advertised.

[Linux DRM 6.19](https://github.com/torvalds/linux/blob/v6.19/drivers/gpu/drm/drm_edid.c#L5460-L5479) reads physical CTA collections before embedded CTA collections. Each static HDR block replaces the four transfer flags and the type 1 metadata flag. On a display with conflicting duplicates, deleting a later SDR-only block can expose PQ to Linux. Activation checks cover that final interpretation as well as CTA’s first block. The optional content luminance fields are separate. Linux updates each of their raw codes only when that slot is present.

[DisplayID 2.1a](https://vesa.box.com/v/VESADisplayID), linked by the [UEFI registry](https://uefi.org/PNP_ACPI_Registry), distinguishes native panel depth from accepted signal depths. The native field has no 14 bpc code. Its three native luminance fields use positive binary16 values or three negative zeros. The checks cover all 256 optional color and EOTF combinations, including native gamma in a different section. Custom definition payloads remain outside these probes.

## Independent signal references

The [W3C CSS Color 4 draft](https://www.w3.org/TR/2026/CRD-css-color-4-20261217/#predefined-sRGB), sections 10.2–10.4, illustrates why coordinates and transfer functions are separate. Linear sRGB has the same primaries as sRGB but a different response. Display P3 uses the sRGB response with different red and green primaries. [Khronos Data Format 1.4.0](https://registry.khronos.org/DataFormat/specs/1.4/dataformat.1.4.inline.html), sections 14.1 and 14.9, corroborates the existing sRGB, BT.709 and Display P3 vectors. Khronos sections 13.3.1 and 13.3.2 distinguish the encoded sRGB breakpoint for decoding (0.04045) from the linear-light breakpoint for encoding (0.0031308).

[ITU-T H.273 V4](https://www.itu.int/rec/T-REC-H.273-202407-I/en) was reviewed on 2026-12-17. For Table 2 entries 1, 9, 11 and 12, the probes compare the exact primary and white coordinates with the source decimals before rounding to the EDID and DisplayID grids. Table 3 also gives the forward PQ equation. The probe uses it to recover each 12-bit code from the luminance returned by the editor.

The [W3C PNG Third Edition Recommendation](https://www.w3.org/TR/2025/REC-png-3-20250624/#11sRGB), §11.3.2.5 Table 17, gives all eight sRGB coordinates in hundred-thousandths, starting with white. The probe compares those integers before EDID rounding. PNG’s compatibility image gamma of 45455/100000 has a reciprocal that rounds to 2.20. This corroborates the editor’s approximation. It does not define an EDID requirement or replace the piecewise sRGB curve.

Eleven examples in [the signal checks](check.py) pair a video signal with the corresponding CTA declarations. The three numbers in each example identify the primaries, transfer characteristics and matrix coefficients in H.273. For example, matrix 9 selects non-constant luminance in BT.2020 and matrix 10 selects constant luminance. Matrix 14 covers ICtCp with PQ or HLG. CTA defines the record bytes separately. A display can advertise several inputs at once, so these flags alone cannot identify an active signal.

[ITU-T H series Supplement 19](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-H.Sup19-202104-I%21%21PDF-E&lang=e&type=items#page=18), §§7.2.4–5 Tables 6–7, pairs BT.2020 RGB and non-constant luminance YCC with SDR, PQ and HLG. Table 7 also includes PQ with ICtCp. The separate HLG with ICtCp case follows H.273. PNG §11.3.2.6 examples 1–2 use full-range RGB for PQ and HLG. The probe checks that their first three code points match the corresponding narrow-range ITU-T examples. The range flag stays outside the colorimetry and HDR checks.

For transfer 13 the matrix distinguishes the sRGB and sYCC examples. H.273 section 8.2 defines the curve junction by continuity of both value and slope. The [ICC registry](https://registry.color.org/rgb-registry/srgb) also gives the linear-light breakpoint of 0.0031308. These checks cover advertised inputs. They do not apply a transfer curve to image pixels or derive the editor's 2.20 policy from H.273.

## Editions and interpretation limits

[EDID 1.3](https://glenwing.github.io/docs/VESA-EEDID-A1.pdf) allows an unspecified base gamma. In [EDID 1.4](https://glenwing.github.io/docs/VESA-EEDID-A2.pdf), FFh refers to extension data, including for active additional white points. The application recognizes decoded transfer data in DI-EXT, CTA transfer records and DisplayID. Its check establishes presence. It cannot prove that an unknown private record carries the correct curve for a particular white point.

The [ASTRODESIGN VA-1845 manual, p. 138](https://www.astrodesign.co.jp/english/astro/Update/model/VA-1845/Manual_Ver1_00_UtilitySoft.pdf#page=138) offers white, red, green or blue and enables increments for tag 5 payloads of 7, 15 or 31 bytes. The initial level ranges from 0 to 63 and each increment from 0 to 255. The [EDID checks](../edid/check.py) exercise the resulting CTA headers `A7`, `AF` and `BF`. [CTA-861-I Tables 62 and 64](sources.csv) assign primary tag 5 to this curve and extended tag 5 under primary tag 7 to colorimetry.

Two printed ranges conflict with their encodings. EDID 1.4 Table 3.13 begins at 01h, while its formula, stated lower bound and Table 3.30 give 00h for 1.00. DisplayID Table 4-15 prints 3.754, while its formula, FFh sentinel and Table 4-30 give 3.54 as the last numeric value. Both probes exercise every available numeric code from 00h to FEh.

The [CTA catalogue](https://www.cta.tech/standards/a-dtv-profile-for-uncompressed-high-speed-digital-interfaces/) lists J as the successor to I and its amendment. The rule register cites publicly visible [I](https://www.scribd.com/document/800341552/ANSI-CTA-861-I-Errata-Updated) and [861.7](https://studylib.net/doc/28165048/cta-861.7-final) texts on third-party mirrors. Table numbers follow I before the amendment removed Table 84. Full CTA J, IEC sRGB and VESA DTCDB clauses were unavailable. No standards documents or external software are redistributed.

**Reading the brightness fields.** The [VESA DisplayHDR criteria](https://displayhdr.org/performance-criteria/) distinguish an 8% patch from a brief full-screen flash and a sustained full-screen measurement. The examples here decode and preserve what the display declares. Establishing a DisplayHDR tier requires measurements of the panel.
