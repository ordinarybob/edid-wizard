# Public standards and test data

Use this directory to trace a field from the publication that defines it to the code that reads or writes it. Each family has an edition list in `sources.csv`, field-level references in `rules.csv`, and an offline checker. The tables and generated examples give the expected values independently of the editing path.

## Find the relevant rule

| Family | What to look up |
| --- | --- |
| [EDID and extensions](edid/README.md) | E-EDID Releases A1 and A2, descriptor fields, VTB, DI, LS, data blocks and extension maps |
| [Identification](identity/README.md) | PNP manufacturer IDs, alternative identifiers, IEEE code order, product names, language and country codes |
| [Timing](timing/README.md) | VESA DMT 1.0 revision 13, GTF 1.1, CVT 1.2 with errata and CVT 2.1 including reduced blanking |
| [CTA video](cta/README.md) | CTA-861-I with errata, CTA-861.7, VIC assignments, format references, 4:2:0 and optimized video timings |
| [DisplayID](displayid/README.md) | VESA DisplayID 2.1a, older structures, Type I through X timings and CTA wrappers |
| [Audio](audio/README.md) | Short audio descriptors, formats, channel counts, speaker positions and room declarations |
| [Color and HDR](color/README.md) | Primaries, transfer functions, luminance and static metadata |
| [HDMI](hdmi/README.md) | HDMI vendor and Forum records, clocks, link codes, compression and extension counts |
| [DisplayPort](displayport/README.md) | VESA organization data, compression pass-through, embedded panels and monitor ranges |
| [Vendor records](vendor/README.md) | Manufacturer-specific fields, version handling and unrecognized data |
| [Linux](linux/README.md) | DRM connector identity, kernel interpretation, firmware precedence and driver limits |

For example, a [Type VII timing on DisplayPort](displayport/rules.csv) can depend on the DSC target in a different extension. Look up `DP05`, read its source and locator, then run the indicated probe. A rule identifier is local to its family. In each `rules.csv`, `source` is the primary reference. The final `supporting_sources` column lists other identifiers from that family’s `sources.csv`, separated by semicolons, or `none`. These references include historical examples and comparisons between implementations. A reference to an edition date or product announcement carries no authority over field values. The inventory checks the references in both directions, including that each source has a named use. The same publication can appear in several families.

A link such as `tests/test_goal_integrity.py::test_displayport_range_review_distinguishes_i915_policy` names a pytest function. For a method, include the class name as in `tests/test_bootloader_backends.py::TestActiveLoaderProbe::test_failed_bootctl_respects_partial_loader_identity`. The inventory checks the exact function or method. The Linux release check also requires passing results for each named test, including the browser check for the warning about receiver support.

## Reproduce the checks

From the source root, use Python 3.10 or later with the standard library. The checks run offline and need no display, administrator access or application server.

```bash
python3 -I -B standards/check.py .
python3 -I -B standards/displayport/check.py .
```

The first command checks all families. The second selects one. To test a separate installation, replace the final dot with the directory containing the installed `edid_wizard` package. Keep this evidence directory beside the source tests. The [release test](../tests/test_release.py) checks that the source archive carries the same files and repeats the probes on a fresh installation from its wheel.

The combined checker verifies the source and rule tables, code and test paths, local references and SHA-256 fingerprints before invoking the probes. It normalizes CRLF to LF when comparing reference files. The checker refuses optimized Python because the probes use assertions.

Review any change in data or tests against the cited source. Seven numeric tables also have SHA-256 checks in their family scripts so they can be verified independently. If a reviewed change affects one of these files, first update its digest in the corresponding `check.py` using the file bytes with CRLF normalized to LF.

| Script | Tables |
| --- | --- |
| [Identity](identity/check.py) | `languages.csv`, `countries.csv`, `aliases.csv` |
| [Timing](timing/check.py) | `dmt.csv`, `formulas.csv` |
| [CTA](cta/check.py) | `vic.csv`, `ovt.csv` |

Run `python3 -I -B standards/check.py . --record` from the source checkout. It replaces the combined fingerprints only after the independent checks pass. Review the fingerprint changes alongside the new cases.

## Read the evidence correctly

The Linux release index uses keys such as `displayport/DP05` (the release index and pinned in-memory C-reader runs below are external release-verification artifacts outside this repository, while `standards/check.py` runs the offline Python probes in-tree). The `check` column in each family’s `rules.csv` determines what evidence the index records.

| Index entry | What it establishes |
| --- | --- |
| `named` | A named pytest function has passing cases in the source suite. The entry gives the test link, the number of passing cases including parameter variations, and how many of those also passed in the installed wheel’s browser suite. |
| `modules` | The linked test file has at least one passing source case. The link alone cannot identify which case checks this rule. |
| `installed_probes` | The family checker called the named function, such as `check.py#wire`, while checking the installed wheel. Several rules can share one probe. |
| `notes` | A `partial` or `unavailable` row has a note or `none` in place of an executable check. |

For ED-082 and DP11 the release also runs the pinned Linux readers in user space against in-memory transports. It compares every transfer for 256 EDID block addresses and the logical reads and returned data for [eleven DPCD cases](displayport/receiver.csv). The offline probes independently check the assembled EDID and expected receiver selections. Physical bus activity and negotiated link settings remain outside those checks.

The `status` column describes the basis for each rule. Read it separately from the test evidence.

| Status | Meaning |
| --- | --- |
| `normative` | A specific published requirement was located. The row cites its clause or table and a corresponding check. |
| `implementation` | A reference implementation, driver or project behavior supplies the comparison. |
| `partial` | The row records a limited check, publication context, an ambiguity or behavior outside the available test environment. |
| `unavailable` | The required text could not be verified using public sources. No certification credit is implied. |

Read the **access** column as well. It distinguishes a publisher download from a third-party copy, an official announcement, a registry, a public implementation and a catalogue entry. A clause read on a public mirror still needs its edition and provenance checked. A later publication can change an older rule. In particular, the available [CTA-861-J listing](https://www.cta.tech/standards/a-dtv-profile-for-uncompressed-high-speed-digital-interfaces/), [HDMI 2.2 overview](https://www.hdmi.org/spec/hdmi2) and [VESA catalogue](https://vesa.org/vesa-standards/) do not establish every current byte assignment or transport requirement. The family lists identify the earlier editions and public amendments used for each field.

The library contains project explanations, selected factual values and reproducible checks. Full standards, proprietary attachments, private monitor reads and registry dumps stay outside the distribution. Rights in linked publications remain with their owners. A successful run verifies the listed inputs and comparisons. It cannot predict the picture a particular driver and display will produce. Read the [editing guide](../STANDARDS.md) before applying changes.
