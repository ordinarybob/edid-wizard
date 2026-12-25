# Manufacturer and product identity

A display can give a three-letter ID in its base EDID and a 24-bit company identifier in another block. [UEFI](https://uefi.org/PNP_ACPI_Registry) reserves `CID` for that second form. A company can also use a specific PNP ID with a CTA identifier when both represent the same manufacturer.

| Record | Example | Encoded bytes |
| --- | --- | --- |
| EDID manufacturer | CID | `0D 24` |
| [DisplayID 2.1a](https://vesa.box.com/v/VESADisplayID) product identification | 12-34-56 | `12 34 56` |
| [CTA-861.7](https://shop.cta.tech/products/cta-861-7) product information | 12-34-56 | `56 34 12` |

The identifier in the last two examples is synthetic. The same tests exercise all five IEEE assignments used for vendor decoding, as recorded in [registries.json](registries.json). A product name in version 0 of the first CTA product information block takes precedence over the base name. The raw descriptor remains available for editing. The app escapes control characters in the displayed product name.

When you change the base ID to `CID`, the editor checks the first CTA Product Information Data Block (PIDB) in document order, including CTA records inside DisplayID. The compact record `E4 21 56 34 12` supplies all three identifier bytes. The truncated record `E3 21 56 34` supplies only two. In that case, a DisplayID 2.x product identification block can provide the missing identity. Removing that sole source blocks export and activation.

[The editor checks identifier presence separately from the product name](../../tests/test_cta_auxiliary.py). Three zero bytes count as a complete field without establishing a registered assignment. An inherited invalid name or an unrecognized version leaves a complete identifier readable. The editor still rejects newly introduced name errors.

## Reproduce

From the project root run `python3 -I -B standards/identity/check.py .`. The check constructs all 65,536 bit patterns independently, including the reserved high bit, and compares the codec and write diagnostics. There are 17,576 legal three-letter encodings. A legal encoding alone conveys no registration or ownership.

The [UEFI export](https://uefi.org/PNP_ID_List) retrieved on 16 December 2026 contained 2,557 records. The latest approval date in that export was 28 January 2025. Exactly 2,552 fields match three uppercase ASCII letters verbatim. Three end in a nonbreaking space, one uses lowercase and one includes an at sign. The reference preserves these spelling exceptions. The encoder refuses each verbatim value.

The [IEEE listings](https://standards.ieee.org/products-programs/regauth/) supplied 40,709 MA-L rows with 40,706 distinct assignments, 233 CID rows, 6,740 MA-M rows and 7,349 MA-S rows. MA-M and MA-S have longer assignments. Their prefixes alone cannot establish ownership of a 24-bit identifier.

To compare another snapshot, save the five CSV exports linked by the `download` fields in [registries.json](registries.json) as `pnp.csv`, `oui.csv`, `cid.csv`, `mam.csv` and `mas.csv` in a separate directory. Run `python3 -I -B standards/identity/registry.py DIRECTORY`. It checks the raw SHA-256 digests, distinct assignment digests and the selected wire assignments. It reports changes without replacing the reference. No network access is needed during application use or testing.

Registry membership can change. These snapshots serve as evidence for the decoder. The app never silently rewrites IDs from company names. It rejects changes of CTA manufacturer identifier during activation. It cannot establish that two unrelated labels belong to the same legal entity or that a particular company authorized a particular EDID.

The [UEFI PNP list](https://uefi.org/PNP_ID_List) records `ADV` for Advanced Micro Devices Inc. The IEEE snapshot lists `00-00-1A` for Advanced Micro Devices. The check pairs `04 96` in the base with `1A 00 00` in the PIDB, then substitutes another assigned OUI while keeping the base fixed. Activation refuses the substitution. A spelling comparison cannot enforce the same-manufacturer rule for arbitrary files. [The IEEE assignment FAQ](https://standards.ieee.org/faqs/regauth/) explains that private listings can hide the assignee, related companies can share an assignment and a sale can transfer it.

See [the source index](sources.csv) and [the field checks](rules.csv) for edition and clause details.

## Localized strings

[LS-EXT Release A](https://vesa.app.box.com/s/vcocw3z73ta09txiskj7cnk6289j356b/file/93518364940#page=11) gives each language and country a 15-bit field. Its references on page 5 point to ISO 3166-1 numeric codes. The later text mentions part 3, which covers former names according to [Statistics Canada, pp.4 and 33](https://www.statcan.gc.ca/en/media/3216#page=4). The editor uses the stated numeric representation. It retains older, private and unrecognized codes and reports unlisted values.

- [Language codes and compressed bytes](languages.csv) cover the 506 distinct three-letter spellings in the [Library of Congress export](https://www.loc.gov/standards/iso639-2/ascii_8bits.html). [Twenty pairs](aliases.csv) have bibliographic and terminology forms. The private range QAA through QTZ is allowed separately.
- [Numeric country codes](countries.csv) include every row with ISO codes in the [UN M49 overview](https://unstats.un.org/unsd/methodology/m49/overview/) plus code 158 from the [UN methodology notes](https://unstats.un.org/unsd/methodology/m49/), confirmed alongside TW and TWN by [Statistics Canada](https://www.statcan.gc.ca/en/media/3216#page=7). The reference includes leading zeros.
- The checks combine an odd-numbered country with every language and an English label with every listed country. The low country bit shares an octet with the high language bits. These tests catch overlap and misplaced bits.

## Inspecting a product identifier

[JetKVM's default record](https://github.com/jetkvm/kvm/blob/d5afd0ac2a15/internal/native/video.go#L21) puts 30 52 53 on the wire. CTA-861.7 Table 122 places the most significant octet last, giving 53-52-30. Its first octet sets the group bit. The reverse ordering has the same checksum. EDID Wizard reports the issue and keeps the bytes. Verify an assignment with the manufacturer before changing it. A display name cannot establish ownership.
