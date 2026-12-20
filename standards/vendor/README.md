# CTA vendor data evidence

The review date is 2026-12-20. This directory covers AMD FreeSync, Dolby Vision, Dolby Audio, HDR10+ and the handling of other vendor identifiers. See [HDMI](../hdmi/README.md) for the HDMI and Forum blocks, [color](../color/README.md) for static HDR and [audio](../audio/README.md) for CTA audio formats.

## Evidence and limits

The [CTA catalogue](https://www.cta.tech/standards/a-dtv-profile-for-uncompressed-high-speed-digital-interfaces/) identifies **ANSI/CTA-861-J, October 2025** as the successor to I, incorporating the June 2024 amendment. The field review used public, unauthenticated mirrors of [CTA-861-I with errata](https://www.scribd.com/document/800341552/ANSI-CTA-861-I-Errata-Updated) and [CTA-861.7](https://studylib.net/doc/28165048/cta-861.7-final). References to I use its original table numbers.

[Sources](sources.csv) records the public access paths, edition details and implementation versions. [Rules](rules.csv) distinguishes normative field definitions, implementation behavior, partial checks and unavailable clauses. CTA defines how a record is framed. Private field meanings below come from public implementations unless a publisher definition is identified.

The [AMD overview](https://www.amd.com/en/products/graphics/technologies/freesync.html) describes FreeSync over HDMI separately from Forum VRR. It has no byte-level AMD VSDB map. [Dolby](https://professional.dolby.com/licensing/) and [HDR10+ Technologies](https://hdr10plus.org/hdr10_faq/is-hdr10-an-open-royalty-free-standard/) describe access through their respective licensing or adopter programs. The review did not obtain those field tables or full J clauses. No registration, agreement, external implementation code, standards publication or monitor capture is included.

A declared FreeSync range and usable VRR in a specific driver are different questions. [AMD’s explanation](https://www.mail-archive.com/amd-gfx@lists.freedesktop.org/msg153132.html) says that a zero VCP code means there is no dynamic on/off control. In [one kernel revision](https://kernel.googlesource.com/pub/scm/linux/kernel/git/torvalds/linux/%2B/bae28a1b11f422d0214654800d9425e042295c71/drivers/gpu/drm/amd/display/amdgpu_dm/amdgpu_dm_connector.c), `amdgpu_dm_update_freesync_caps` also clears capability for zero on HDMI and certain DisplayPort converters. Check the driver actually in use.

The [Linux KMS structure](https://docs.kernel.org/gpu/drm-kms.html#c.drm_amd_vsdb_info) identifies two luminance ranges at maximum and minimum backlight. The editor retains all four codes in order. Those bytes alone cannot establish the luminance of the panel.

### What the early examples confirm

These examples illustrate the layouts the editor reads. They do not establish current vendor requirements.

* [ATI’s Tables 1–3](https://patents.google.com/patent/US10706812B2/en) use a placeholder identifier. With its first byte at offset 0, the 40–144 Hz limits occupy offsets 5 and 6 and the four luminance codes occupy 9–12, matching the AMD version 2 parser.
* [Amlogic’s U-Boot decoder](https://nest-open-source.googlesource.com/manifest_repos/u-boot/%2B/5e15fb1fe70ac2857e056ad5d238ad8e3373fdb5/common/hdmi_edid_parsing.c#218) checks for a 25-byte Dolby Vision version 0 payload. The extended tag and identifier take four bytes, leaving 21 vendor bytes. EDID Wizard preserves that longer form verbatim and disables field edits for it. The public example below covers the shorter layout.
* [Dolby’s example (paragraphs 148–149)](https://patentimages.storage.googleapis.com/77/3d/07/a01c938231d6fc/US20180278963A1.pdf#page=13) describes the 12-bit primary coordinates, white point and luminance data read by the Vision version 0 parser.
* [HDR10+ System Whitepaper, Figure 3](https://hdr10plus.org/wp-content/uploads/2023/11/HDR10_WhitePaper.pdf#page=7) distinguishes the display’s capability block (VSVDB) from the HDMI metadata frame (VSIF). The editor reads the VSVDB.

## Reproduce the checks

Run from a checkout containing the standards directory. The final argument selects the directory containing the application package.

```sh
python3 -I -B standards/vendor/check.py .
```

The checker uses the standard library and the selected application. It computes checksums for synthetic documents in memory, compares exact bytes and exercises draft, export and activation validation. A mismatch exits nonzero. It never contacts a display, changes the desktop, writes an override or uses a network.

CTA wire examples include the one-byte tag and length. Count bits from zero at the least significant end. Empty CSV cells indicate fields absent from that layout. Field combinations test storage and boundaries. They do not establish product certification, usable link rates or a working display pipeline.

## Framing and identifiers

The [Microsoft byte layout](https://learn.microsoft.com/en-us/windows-hardware/drivers/display/images/specialized-displays-vsdb.png) specifies a 21-byte payload for tag 3. After `5C 12 CA` and the version byte, bits 0–4 identify the primary use. Version 3 uses bit 6 for desktop participation and bit 5 for permission to use other Windows compositors. Versions 1 and 2 should clear both flags. [Microsoft’s usage guide](https://learn.microsoft.com/en-us/windows-hardware/drivers/display/specialized-monitors-edid-extension#vendor-specific-data-block-vsdb) assigns version 2 to headsets used by non-Microsoft compositors even with the flag clear. [edid-decode](https://android.googlesource.com/platform/external/edid-decode/+/2bdd37f940d987e84b8091101e20f0218db21bdd/parse-cta-block.cpp#1097) provides an independent interpretation.

For example, `03 44` means desktop productivity with desktop participation enabled. The inspector summarizes versions 1–3 and preserves the 16-byte identifier in the raw data. There is no field-level writer. The [Linux activation rule](../linux/README.md#desktop-participation) also accounts for DisplayID headset declarations.

* **Vendor-specific data block (VSDB).** Tag 3 has a three-byte identifier followed by at most 28 private bytes. The video (VSVDB) and audio (VSADB) forms use tag 7 and extended tags 1 and 17 respectively. The extended tag counts toward the length and leaves up to 27 private bytes. A short identifier cannot borrow from the next record. The checks exercise both physical CTA and embedded DisplayID collections.
* **Identity.** [Wire examples](vendors.csv) use eleven [IEEE assignments](https://standards.ieee.org/products-programs/regauth/) from the MA-L and CID exports [fingerprinted here](../identity/registries.json). Reverse the three numeric identifier bytes on the wire. Microsoft and UHD Alliance are [company IDs](https://standards.ieee.org/products-programs/regauth/cid/). Microsoft calls its identifier an OUI in the [specialized display specification](https://learn.microsoft.com/en-us/windows-hardware/drivers/display/specialized-monitors-edid-extension). Its example uses a synthetic 16-byte container ID. The application identifies these organizations and retains their private bytes.
* **SL-HDR example.** [ETSI TS 103 433-2 V1.3.1 §E.5.2, Table E.3](https://www.etsi.org/deliver/etsi_ts/103400_103499/10343302/01.03.01_60/ts_10343302v010301p.pdf#page=41) shows CID `EA9FB1` as `B1 9F EA` after extended tag 1. The table declares five payload bytes but numbers the final row 7. This informative example illustrates identifier order only. It supplies no test vector for the private flags.
* **Dispatch.** The tag, extended tag where present, and identifier select a service. Dolby video and audio use the same identifier. Known services stay separate even in one collection. CTA permits distinct vendor records and leaves concatenation to the vendor. The application preserves individual records, requires a specific index for ambiguous edits and applies additional delivery checks to known duplicate or conflicting versions.

## Repeated opaque records

Under CTA-861-I §7.6, immediately after Table 123, a sink may not repeat a service with the same secondary identification. That identity can include vendor-defined fields beyond the OUI. Two identical records necessarily repeat the same identifier. Normal export therefore rejects new exact duplicates of opaque CTA vendor, video or audio records across physical and embedded collections. Different private bytes alone cannot prove that the service identifiers differ. Unknown layouts remain unverified.

For activation, EDID Wizard counts each distinct opaque CTA tag and payload across physical and embedded collections. For DisplayID records such as vendor tag `7Eh`, the key also includes the revision byte. A display advertising two identical records can retain or remove a copy, subject to the other checks. A source with two different payloads cannot establish support for two copies of the first. The CTA rule does not extend to a native DisplayID vendor block. A structurally valid offline draft can retain repeated records for inspection and repair. The [occurrence tests](../../tests/test_vendor_signalling.py) cover both carriers and mixed CTA collections.

## FreeSync limits

[AMD vectors](amd.csv) use decimal hertz and hexadecimal feature, VCP and luminance bytes. In the [pinned Linux DRM decoder](https://raw.githubusercontent.com/torvalds/linux/141b164bbe186423e295b139e40e8e2d11cf1341/drivers/gpu/drm/drm_edid.c), offsets begin at the first identifier byte. The version minima are 8, 13 and 15 bytes. Feature bit 0 enables FreeSync. Version 3 uses a separate maximum at index 13 plus 256 times the low two bits at index 14. For a 21-byte payload add 1024 times the low two bits at index 20. The active range and a lower legacy maximum at index 6 are compared separately. For example, narrowing 360 Hz to 300 Hz leaves a 144 Hz legacy limit intact.

The 21-byte ceiling belongs to this Linux parser. [CRU 1.5.3](https://www.monitortests.com/forum/Thread-Custom-Resolution-Utility-CRU) can keep payloads through 31 bytes and reads a ten-bit maximum on longer records. [edid-decode 1.32.0](https://deb.debian.org/debian/pool/main/v/v4l-utils/v4l-utils_1.32.0.orig.tar.xz) reports the legacy field and describes its interpretation of other AMD fields as reverse engineering. For 22–31 bytes the application shows a prefix interpretation and a warning. It retains opaque suffixes and permits offline edits. Such a record supplies no verified Linux range. Automatic caps cannot rely on it, and activation allows the unchanged record or its removal. Newer unknown versions within the accepted lengths follow Linux's version 3 interpretation with a warning. [AMD’s explanation of the Linux change](https://kernel.googlesource.com/pub/scm/linux/kernel/git/tip/tip/%2B/5c1a6c9736a62e8339a4028142a46c133276204d) describes backward compatibility as an expectation. That is enough for a labeled reading. Without a verified layout the editor keeps the raw bytes available and omits the individual field controls.

## Dolby and HDR10+

The version 2 Dolby Vision 4:4:4 field selects a single depth. A [public Amlogic sender](https://nest-open-source.googlesource.com/manifest_repos/u-boot/%2B/06419a4bae2adcdd0ed4e73f93f3f40a82172e45/drivers/amlogic/media/osd/dv/dolby_vision.c#353) uses different modes for selector 1 (10 bits) and selector 2 (12 bits) on interfaces 1 and 3. Activation allows keeping the selected depth or clearing it. Switching from one nonzero selector to the other requires a separate display capability that the original field cannot establish. The probes check both directions.

[Vision vectors](vision.csv) store coordinate numerators and a common denominator in the grid column. Version 0 packs each pair of 12-bit values into three bytes. Version 1 uses 7 or 10 bytes after the identifier, giving compact or explicit primaries. Version 2 uses at least 7 and can carry a private suffix. Version 0 and 1 lengths outside the exact recognized layouts stay raw. This is more conservative than [libdisplay-info 0.4.0](https://deb.debian.org/debian/pool/main/libd/libdisplay-info/libdisplay-info_0.4.0.orig.tar.bz2), which also interprets some longer forms.

Version 1 encodes luminance directly. For the other two versions, divide the 12-bit PQ level by 4095 and use [ITU-R BT.2100-3 Table 4](https://www.itu.int/dms_pubrec/itu-r/rec/bt/R-REC-BT.2100-3-202502-I%21%21PDF-E.pdf#page=6). The expected values use 54-digit decimal arithmetic rounded to 15 significant figures. See also the [standalone transfer-function checks](../color/check.py). The wire probes exercise all 32 steps of each version 2 PQ field, all four interface and depth codes, and exact rejection of unrepresentable PQ requests. An activated Vision block must fit a single original profile, with no added interface, input depth, dimming capability or expanded luminance interval.

The checker exercises all 32 combinations of the five Dolby Audio flags, version 1 editing and preservation of unrelated bits and tail bytes. It checks all 256 HDR10+ field combinations as byte representations. The application follows edid-decode by showing numeric indices. libdisplay-info expects application version 1 and reports peak index zero as reserved. Successful storage of another code gives no assurance of interoperability. Changes to HDR10+, Dolby Audio and opaque payloads require offline use because a compatible hardware subset cannot be established here.
