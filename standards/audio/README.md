# CTA and HDMI audio evidence

This review covers the audio declarations in an EDID. It checks Basic Audio, Short Audio Descriptors (SADs), speaker masks, room geometry, speaker locations, HDMI multistream and legacy HDMI 3D audio. The review date is 2026-12-17.

[CTA lists ANSI/CTA-861-J](https://www.cta.tech/standards/a-dtv-profile-for-uncompressed-high-speed-digital-interfaces/) from October 2025 as the successor to I with the June 2024 amendment incorporated. The [HDMI Forum](https://hdmiforum.org/about/faq/) identifies HDMI 2.2 as current. Full J and HDMI 2.2 clause text requires separate access. Neither edition was certified here.

[Sources](sources.csv) separates publisher catalogues from visible standards text on third-party mirrors and public decoder implementations. The field references use [CTA-861-I with errata](https://www.scribd.com/document/800341552/ANSI-CTA-861-I-Errata-Updated), [CTA-861.7](https://studylib.net/doc/28165048/cta-861.7-final), [HDMI 1.4b](https://studylib.net/doc/26994387/hdmi1.4b), [HDMI 2.1](https://it.scribd.com/document/797508292/HDMI2-1) and [HDMI 2.1b Amendment A2](https://www.scribd.com/document/822301883/Amendment-No-A2-to-HDMI-Specification-Version-2-1b-for-Forum-Members). The mirrors are unauthenticated. No standards publication, decoder code or captured EDID is bundled here.

[Rules](rules.csv) maps field requirements to application code and checks. Normative rows identify the applicable edition. Implementation rows describe independent decoder behavior. Partial rows explain limits on coverage or interpretation. Unavailable rows identify editions for which public metadata did not establish the clauses. The audio changes in §9 of the amendment are more extensive than the publisher catalogue summary. The original room, location block, location descriptor and coordinates tables 104–107 become 103–106.

## Reproduce the checks

From a checkout containing the standards directory, run the following command. The final argument selects the directory containing `edid_wizard`.

```sh
python3 -I -B standards/audio/check.py .
```

The checker uses Python's standard library and the selected application. It builds synthetic documents in memory, checks exact serialized bytes and exercises acceptance and refusal on export and activation paths. It exits nonzero on a mismatch. It never queries displays, writes an EDID, changes the desktop or contacts a network. To check saved captures locally, append their paths after the application directory. Each capture must include a revision 3 CTA collection with explicit, editable SADs. The optional check verifies both unchanged validation paths, walks the audio records independently and compares the original bytes after re-encoding each descriptor. Captures and their hashes stay out of these tables.

## Read the vectors

* [SADs](sad.csv) contains 28 independent three-byte examples across the fourteen direct audio formats and eleven assigned extension codes. Rates are in kHz. Depths are in bits. The wire, rate mask and flag mask use hexadecimal. Other numbers are decimal. Empty fields are inapplicable. Count channels from one. In LPCM 3D, bits 3 and 4 of the encoded channel count occupy the high bits of bytes one and two. The probes vary each rate and flag separately and exercise all 32 channel counts.
* [Speakers](speakers.csv) maps zero-based speaker bits to individual location IDs and channel counts. For each edition column, sum `1 << bit` for rows marked 1. I assigns `0x07FFBF` in the Speaker Allocation Data Block (SADB). The amendment assigns `0x000FBF`. The Room Configuration Data Block (RCDB) retains `0x07FFBF` in its speaker presence mask. In the RCDB, legacy bit 6 refers to the same pair as bit 3. It adds no second pair when both are present. The field, location ID and channel columns use the earlier CTA mapping. The decoder_field column gives the corrected decoder names for the seven SADB bits it accepts without a deprecation warning.
* [HDMI](hdmi.csv) has seven short stream declarations and three legacy records. The wire column includes the CTA tag and length byte. Speaker masks are hexadecimal integers written least significant byte first. The three synthetic masks use the full layouts from HDMI 2.1 Tables 8-9 through 8-11. The final high nibble selects the layout. The probes test storage, declared bounds and reserved positions. Actual audio transmission and the complete set of allowable partial layouts are outside these checks.

## Compatibility decisions

**Basic Audio.** A set bit in a physical CTA header can stand alone. For HDMI it covers stereo LPCM at 32, 44.1 and 48 kHz. Adding an explicit 16-bit SAD for those rates produces `09 07 01`. The editor never manufactures that SAD or a speaker record when reading the bit. Embedded CTA collections have no separate header.

**Codec fields.** CTA-861-I Table 41 assigns extension 7 to DRA. Tables 72–79 omit a dedicated DRA layout. The three-bit channel field and seven rate positions follow [libdisplay-info 0.4.0](https://deb.debian.org/debian/pool/main/libd/libdisplay-info/libdisplay-info_0.4.0.orig.tar.bz2) and [edid-decode 1.32.0](https://deb.debian.org/debian/pool/main/v/v4l-utils/v4l-utils_1.32.0.orig.tar.xz). Codec-specific fields remain numeric where the CTA tables delegate their meaning. A format byte alone cannot establish a proprietary decoding feature.

**Speaker layouts.** CTA extension revision 3 alone cannot identify the speaker table. CTA-861.7 Table 80 assigns SADB bit 3 to the back pair (BL/BR) and bit 11 to surrounds (LS/RS). Bit 6 is a legacy alias for the back pair. The [initial edid-decode update](https://www.mail-archive.com/linuxtv-commits%40linuxtv.org/msg48098.html) was followed by a [speaker map correction](https://www.mail-archive.com/linuxtv-commits%40linuxtv.org/msg48099.html). At commit 910ce5d9 the decoder warns outside `0x00007F` and reads SADB bit 3 as surrounds and bit 6 as the back pair. This is implementation evidence. The final J table remains unverified. The RCDB and HDMI audio block have their own maps.

**Presets.** The 5.1 and 7.1 presets retain the CTA-861.7 masks `0x000807` and `0x00080F`. The legacy presets retain `0x00000F` and `0x00004F`, which match the corrected decoder mapping. The editor identifies the ambiguity and preserves the original field names. Delivery blocks newly set reserved bits 20–23 in the SADB and 19–23 in the RCDB.

**Room capacity.** One LPCM 3D SAD must provide enough channels for both the active location count and the speaker presence mask. The larger count controls. In CTA-861.7 Annex V, example 5 has nine active locations and a 9.1.6 mask requiring 16 channels. The check uses the same counts and mask with synthetic location IDs. It accepts 16 channels and rejects reductions to 15 or nine. Separate SADs cannot be added together.

**Inherited duplicates.** CTA-861-I §7.6 gives the first speaker allocation and the first HDMI audio block precedence. A later duplicate cannot establish support for a broader first declaration. [Linux DRM](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_edid.c.html#5153) at revision 2687c848e578 visits physical CTA extensions before DisplayID collections. Its [speaker allocation helper](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_edid.c.html#5811) reads the first three-byte SADB. The [EDID-Like Data (ELD) builder](https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_edid.c.html#5719) retains the low byte of the last one. Activation checks both Linux views and the document order against the original. Offline export can resolve duplicates differently.

**Coordinates.** Speaker Location Data Blocks may span collections. The editor counts active channels over the whole room. For a stored coordinate byte, interpret it as signed, divide by 64 and multiply by the corresponding maximum in decimetres. Positive X points right, Y forward and Z up. The checker exercises all 256 values and a 32-speaker room in six blocks. Initial scale values are 16, 16 and 8 dm. The initial display centre is 0, 1 and 0. Absent triples stay absent. The display-position requirement for location records follows edid-decode.

**HDMI.** An explicit HDMI-A or HDMI-B input or HDMI vendor block triggers the HDMI dependencies for multichannel One Bit Audio and CTA 3D LPCM. New multistream-only records use the short A2 form. Edits retain the count byte in older records. The legacy 3D descriptors in HDMI extended tag 18 were deprecated in A2. CTA 3D LPCM uses SAD extension 13 and the RCDB instead.

The [October 2025 decoder change](https://www.mail-archive.com/linuxtv-commits%40linuxtv.org/msg48099.html) warns when the older HDMI block carries one or more 3D audio descriptors. The editor keeps this advisory separate from validation. A short multistream record, a legacy header with a zero count and a CTA extension-13 SAD do not trigger it. This check records decoder behavior. It does not establish the text of HDMI 2.2.
