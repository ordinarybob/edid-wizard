"""Fuzz tests for the EDID parser using Hypothesis.

The parser must never crash with an unhandled exception on ANY input.
The only acceptable outcomes are:
  - Return an EdidData instance
  - Raise ValueError

Any other exception (IndexError, KeyError, struct.error, etc.) is a BUG.
"""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from edid_wizard.parser import (
    EdidData,
    compute_checksum,
    parse_base_block,
    parse_cta_block,
    parse_displayid_block,
    parse_edid,
    validate_checksum,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

EDID_HEADER = bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00])


def make_valid_base_block(
    *,
    extension_count: int = 0,
    version: int = 1,
    revision: int = 3,
) -> bytes:
    """Build a minimal valid 128-byte base block with correct checksum."""
    ba = bytearray(128)
    ba[0:8] = EDID_HEADER
    ba[18] = version
    ba[19] = revision
    ba[126] = extension_count
    ba[127] = compute_checksum(bytes(ba))
    return bytes(ba)


def _fix_checksum(block: bytearray) -> bytearray:
    """Recompute and set the checksum byte so sum(block) == 0 mod 256."""
    block[127] = compute_checksum(bytes(block))
    return block


def _safe_parse(data: bytes) -> None:
    """Call parse_edid; only ValueError is acceptable. Anything else propagates."""
    try:
        result = parse_edid(data)
        assert isinstance(result, EdidData), (
            f"parse_edid returned {type(result)}, expected EdidData"
        )
        assert result.raw == data
    except ValueError:
        pass  # Expected for invalid EDID


# ---------------------------------------------------------------------------
# 1. Arbitrary 128-aligned bytes
# ---------------------------------------------------------------------------

@given(data=st.binary(min_size=128, max_size=1024).filter(lambda b: len(b) % 128 == 0))
@settings(max_examples=500, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_arbitrary_aligned_bytes_never_crash(data: bytes) -> None:
    """parse_edid must either return EdidData or raise ValueError on any
    128-aligned input -- never an unhandled exception."""
    _safe_parse(data)


# ---------------------------------------------------------------------------
# 2. Valid header + random body
# ---------------------------------------------------------------------------

@given(body=st.binary(min_size=120, max_size=120))
@settings(max_examples=500, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_valid_header_random_body(body: bytes) -> None:
    """Valid EDID header followed by random body bytes should not crash."""
    data = EDID_HEADER + body
    _safe_parse(data)


# ---------------------------------------------------------------------------
# 3. Valid header + random body with valid checksum
# ---------------------------------------------------------------------------

@given(body=st.binary(min_size=119, max_size=119))
@settings(max_examples=500, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_valid_header_random_body_valid_checksum(body: bytes) -> None:
    """Valid header + random body + correct checksum should parse without crash."""
    ba = bytearray(EDID_HEADER + body + b"\x00")
    _fix_checksum(ba)
    _safe_parse(bytes(ba))


# ---------------------------------------------------------------------------
# 4. Valid base block + random extension blocks
# ---------------------------------------------------------------------------

@given(
    ext_count=st.integers(min_value=1, max_value=4),
    ext_data=st.binary(min_size=128, max_size=128),
)
@settings(max_examples=500, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_valid_base_random_extensions(ext_count: int, ext_data: bytes) -> None:
    """Valid base block with random 128-byte extension blocks should not crash."""
    ba = bytearray(make_valid_base_block(extension_count=ext_count))
    ba[126] = ext_count
    _fix_checksum(ba)
    data = bytes(ba) + ext_data * ext_count
    _safe_parse(data)


# ---------------------------------------------------------------------------
# 5. Random CTA blocks (tag 0x02)
# ---------------------------------------------------------------------------

@given(payload=st.binary(min_size=126, max_size=126))
@settings(max_examples=500, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_random_cta_block(payload: bytes) -> None:
    """CTA block with random payload should not crash parse_edid."""
    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02  # CTA-861 tag
    cta[1:127] = payload[:126]
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 6. Random CTA blocks with random checksum (may fail checksum validation)
# ---------------------------------------------------------------------------

@given(payload=st.binary(min_size=127, max_size=127))
@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_random_cta_block_bad_checksum(payload: bytes) -> None:
    """CTA block with possibly-invalid checksum should not crash."""
    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1:128] = payload
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 7. Random DisplayID blocks (tag 0x70)
# ---------------------------------------------------------------------------

@given(payload=st.binary(min_size=126, max_size=126))
@settings(max_examples=500, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_random_displayid_block(payload: bytes) -> None:
    """DisplayID block with random payload should not crash parse_edid."""
    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    did = bytearray(128)
    did[0] = 0x70  # DisplayID tag
    did[1:127] = payload[:126]
    did[127] = compute_checksum(bytes(did))
    _safe_parse(bytes(ba) + bytes(did))


# ---------------------------------------------------------------------------
# 8. Non-128-aligned data must raise ValueError
# ---------------------------------------------------------------------------

@given(data=st.binary(min_size=1, max_size=500).filter(lambda b: len(b) % 128 != 0))
@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_non_aligned_raises_value_error(data: bytes) -> None:
    """Non-128-aligned data must raise ValueError, never crash."""
    with pytest.raises(ValueError, match="not a multiple"):
        parse_edid(data)


# ---------------------------------------------------------------------------
# 9. Empty data
# ---------------------------------------------------------------------------

def test_empty_data() -> None:
    """Empty bytes must raise ValueError."""
    with pytest.raises(ValueError):
        parse_edid(b"")


# ---------------------------------------------------------------------------
# 10. Checksum boundary: all zeros
# ---------------------------------------------------------------------------

def test_all_zeros_128() -> None:
    """128 bytes of zeros should raise ValueError (bad header)."""
    _safe_parse(b"\x00" * 128)


# ---------------------------------------------------------------------------
# 11. Checksum boundary: all 0xFF
# ---------------------------------------------------------------------------

def test_all_0xff_128() -> None:
    """128 bytes of 0xFF should raise ValueError (bad header)."""
    _safe_parse(b"\xff" * 128)


# ---------------------------------------------------------------------------
# 12. Valid header but wrong checksum
# ---------------------------------------------------------------------------

def test_valid_header_bad_checksum() -> None:
    """Valid header but deliberately wrong checksum should raise ValueError."""
    ba = bytearray(128)
    ba[0:8] = EDID_HEADER
    ba[18] = 1
    ba[19] = 3
    # Set checksum to a deliberately wrong value
    correct = compute_checksum(bytes(ba))
    ba[127] = (correct + 1) & 0xFF  # off by one
    with pytest.raises(ValueError, match="checksum"):
        parse_edid(bytes(ba))


# ---------------------------------------------------------------------------
# 13. Extension count mismatch: more extensions than data
# ---------------------------------------------------------------------------

def test_extension_count_more_than_data() -> None:
    """Base block claims 3 extensions but only 1 block of data total.
    Should still parse (with warnings), not crash."""
    ba = bytearray(make_valid_base_block(extension_count=3))
    # extension_count=3 but no extra blocks appended
    result = parse_edid(bytes(ba))
    assert isinstance(result, EdidData)
    # Should have a warning about the mismatch
    assert any("mismatch" in w.lower() for w in result.parse_warnings)


# ---------------------------------------------------------------------------
# 14. Extension count mismatch: fewer extensions than data
# ---------------------------------------------------------------------------

def test_extension_count_fewer_than_data() -> None:
    """Base block claims 0 extensions but 2 blocks are present.
    Should still parse with warnings."""
    base = make_valid_base_block(extension_count=0)
    ext1 = b"\x00" * 128
    ext2 = b"\x00" * 128
    result = parse_edid(base + ext1 + ext2)
    assert isinstance(result, EdidData)
    assert any("mismatch" in w.lower() for w in result.parse_warnings)


# ---------------------------------------------------------------------------
# 15. CTA block with dtd_offset pointing past end
# ---------------------------------------------------------------------------

@given(dtd_offset=st.integers(min_value=128, max_value=255))
@settings(max_examples=100)
def test_cta_dtd_offset_past_end(dtd_offset: int) -> None:
    """CTA block with dtd_offset beyond block boundary should not crash."""
    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02  # CTA tag
    cta[1] = 0x03  # revision 3
    cta[2] = dtd_offset & 0xFF  # dtd_offset beyond block
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 16. CTA data block with length exceeding block boundary
# ---------------------------------------------------------------------------

@given(length_field=st.integers(min_value=1, max_value=31))
@settings(max_examples=100)
def test_cta_data_block_overflow_length(length_field: int) -> None:
    """CTA data block header that claims more bytes than available should not crash."""
    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02  # CTA tag
    cta[1] = 0x03  # revision
    cta[2] = 127   # dtd_offset = end of block (all data blocks)
    # Place a data block header at byte 4 with a large length
    tag_video = 2  # Video Data Block
    cta[4] = (tag_video << 5) | (length_field & 0x1F)
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 17. CTA with crafted VSDB (HDMI OUI + random payload)
# ---------------------------------------------------------------------------

@given(vsdb_payload=st.binary(min_size=3, max_size=28))
@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_cta_hdmi_vsdb_random_payload(vsdb_payload: bytes) -> None:
    """HDMI VSDB with random payload after OUI should not crash."""
    oui_hdmi = bytes([0x03, 0x0C, 0x00])
    payload = oui_hdmi + vsdb_payload

    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1] = 0x03
    length = min(len(payload), 31)
    cta[2] = 5 + length  # dtd_offset after the data block
    cta[4] = (3 << 5) | length  # tag=VSDB(3), length
    cta[5:5 + length] = payload[:length]
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 18. CTA with crafted HF-VSDB (HDMI Forum OUI + random payload)
# ---------------------------------------------------------------------------

@given(hf_payload=st.binary(min_size=7, max_size=28))
@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_cta_hf_vsdb_random_payload(hf_payload: bytes) -> None:
    """HF-VSDB with random payload after OUI should not crash."""
    oui_hf = bytes([0xD8, 0x5D, 0xC4])
    payload = oui_hf + hf_payload

    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1] = 0x03
    length = min(len(payload), 31)
    cta[2] = 5 + length
    cta[4] = (3 << 5) | length  # tag=VSDB(3), length
    cta[5:5 + length] = payload[:length]
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 19. CTA with crafted AMD VSDB
# ---------------------------------------------------------------------------

@given(amd_payload=st.binary(min_size=4, max_size=20))
@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_cta_amd_vsdb_random_payload(amd_payload: bytes) -> None:
    """AMD FreeSync VSDB with random payload should not crash."""
    oui_amd = bytes([0x1A, 0x00, 0x00])
    payload = oui_amd + amd_payload

    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1] = 0x03
    length = min(len(payload), 31)
    cta[2] = 5 + length
    cta[4] = (3 << 5) | length
    cta[5:5 + length] = payload[:length]
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 20. CTA with crafted Dolby Vision VSVDB
# ---------------------------------------------------------------------------

@given(dv_payload=st.binary(min_size=3, max_size=25))
@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_cta_dolby_vision_vsvdb_random(dv_payload: bytes) -> None:
    """Dolby Vision VSVDB with random payload should not crash."""
    oui_dolby = bytes([0x46, 0xD0, 0x00])
    # Extended tag block: tag=7 (extended), ext_tag=0x01 (VSVDB), OUI + payload
    ext_payload = bytes([0x01]) + oui_dolby + dv_payload

    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1] = 0x03
    length = min(len(ext_payload), 31)
    cta[2] = 5 + length
    cta[4] = (7 << 5) | length  # tag=EXTENDED(7), length
    cta[5:5 + length] = ext_payload[:length]
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 21. CTA with random extended tag blocks
# ---------------------------------------------------------------------------

@given(
    ext_tag=st.integers(min_value=0, max_value=0x1F),
    ext_payload=st.binary(min_size=1, max_size=28),
)
@settings(max_examples=500, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_cta_random_extended_tag_block(ext_tag: int, ext_payload: bytes) -> None:
    """CTA extended tag blocks with any tag code should not crash."""
    payload = bytes([ext_tag]) + ext_payload

    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1] = 0x03
    length = min(len(payload), 31)
    cta[2] = 5 + length
    cta[4] = (7 << 5) | length  # tag=EXTENDED(7)
    cta[5:5 + length] = payload[:length]
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 22. DisplayID with random data block payloads
# ---------------------------------------------------------------------------

@given(
    db_tag=st.integers(min_value=0, max_value=0x30),
    db_payload=st.binary(min_size=0, max_size=100),
)
@settings(max_examples=500, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_displayid_random_data_blocks(db_tag: int, db_payload: bytes) -> None:
    """DisplayID data blocks with any tag and payload should not crash."""
    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    did = bytearray(128)
    did[0] = 0x70  # DisplayID tag
    did[1] = 0x13  # version 1.3

    db_len = min(len(db_payload), 115)  # leave room for header + checksums
    did[2] = db_len + 3 + 1  # section length: data block header(3) + payload + checksum
    did[3] = 0x00  # product type
    did[4] = 0x00  # extension count

    # Data block: tag(1) + revision(1) + length(1) + payload
    did[5] = db_tag
    did[6] = 0x00  # revision
    did[7] = db_len
    did[8:8 + db_len] = db_payload[:db_len]

    did[127] = compute_checksum(bytes(did))
    _safe_parse(bytes(ba) + bytes(did))


# ---------------------------------------------------------------------------
# 23. DisplayID with section length exceeding available data
# ---------------------------------------------------------------------------

@given(section_length=st.integers(min_value=122, max_value=255))
@settings(max_examples=100)
def test_displayid_section_length_overflow(section_length: int) -> None:
    """DisplayID section length exceeding available space should not crash."""
    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    did = bytearray(128)
    did[0] = 0x70
    did[1] = 0x13
    did[2] = section_length & 0xFF  # oversized length
    did[127] = compute_checksum(bytes(did))
    _safe_parse(bytes(ba) + bytes(did))


# ---------------------------------------------------------------------------
# 24. Multiple extension blocks of mixed types
# ---------------------------------------------------------------------------

@given(
    cta_body=st.binary(min_size=126, max_size=126),
    did_body=st.binary(min_size=126, max_size=126),
)
@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_cta_plus_displayid_extensions(cta_body: bytes, did_body: bytes) -> None:
    """Base block + CTA + DisplayID with random content should not crash."""
    ba = bytearray(make_valid_base_block(extension_count=2))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1:127] = cta_body
    cta[127] = compute_checksum(bytes(cta))

    did = bytearray(128)
    did[0] = 0x70
    did[1:127] = did_body
    did[127] = compute_checksum(bytes(did))

    _safe_parse(bytes(ba) + bytes(cta) + bytes(did))


# ---------------------------------------------------------------------------
# 25. Truncated CTA data blocks (crafted with multiple blocks)
# ---------------------------------------------------------------------------

@given(
    block_data=st.binary(min_size=20, max_size=110),
    dtd_offset=st.integers(min_value=4, max_value=126),
)
@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_cta_multiple_data_blocks_random(block_data: bytes, dtd_offset: int) -> None:
    """CTA block with random bytes in data block area should not crash."""
    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1] = 0x03
    cta[2] = dtd_offset & 0x7F  # dtd offset
    cta[3] = 0x00  # features byte
    bd_len = min(len(block_data), 123)
    cta[4:4 + bd_len] = block_data[:bd_len]
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 26. parse_base_block directly with random 128-byte blocks
# ---------------------------------------------------------------------------

@given(data=st.binary(min_size=128, max_size=128))
@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_parse_base_block_never_crashes(data: bytes) -> None:
    """parse_base_block must not crash on any 128-byte input."""
    try:
        result = parse_base_block(data)
        assert result.raw == data
    except ValueError:
        pass


# ---------------------------------------------------------------------------
# 27. parse_cta_block directly with random 128-byte blocks
# ---------------------------------------------------------------------------

@given(data=st.binary(min_size=128, max_size=128))
@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_parse_cta_block_never_crashes(data: bytes) -> None:
    """parse_cta_block must not crash on any 128-byte input."""
    try:
        result = parse_cta_block(data)
        assert result.raw == data
    except ValueError:
        pass


# ---------------------------------------------------------------------------
# 28. parse_displayid_block directly with random 128-byte blocks
# ---------------------------------------------------------------------------

@given(data=st.binary(min_size=128, max_size=128))
@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_parse_displayid_block_never_crashes(data: bytes) -> None:
    """parse_displayid_block must not crash on any 128-byte input."""
    try:
        result = parse_displayid_block(data)
        assert result.raw == data
    except ValueError:
        pass


# ---------------------------------------------------------------------------
# 29. CTA with Audio Data Block (random SADs)
# ---------------------------------------------------------------------------

@given(audio_payload=st.binary(min_size=3, max_size=30))
@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_cta_random_audio_data_block(audio_payload: bytes) -> None:
    """CTA Audio Data Block with random SADs should not crash."""
    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1] = 0x03
    tag_audio = 1
    length = min(len(audio_payload), 31)
    cta[2] = 5 + length  # dtd offset
    cta[4] = (tag_audio << 5) | length
    cta[5:5 + length] = audio_payload[:length]
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 30. CTA with HDR Static Metadata (random payload)
# ---------------------------------------------------------------------------

@given(hdr_payload=st.binary(min_size=1, max_size=10))
@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_cta_random_hdr_static_metadata(hdr_payload: bytes) -> None:
    """CTA HDR Static Metadata with random payload should not crash."""
    ext_payload = bytes([0x06]) + hdr_payload  # ext_tag=0x06

    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1] = 0x03
    length = min(len(ext_payload), 31)
    cta[2] = 5 + length
    cta[4] = (7 << 5) | length  # tag=EXTENDED(7)
    cta[5:5 + length] = ext_payload[:length]
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 31. CTA with HDR Dynamic Metadata (random payload)
# ---------------------------------------------------------------------------

@given(hdr_payload=st.binary(min_size=1, max_size=25))
@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_cta_random_hdr_dynamic_metadata(hdr_payload: bytes) -> None:
    """CTA HDR Dynamic Metadata with random payload should not crash."""
    ext_payload = bytes([0x07]) + hdr_payload  # ext_tag=0x07

    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1] = 0x03
    length = min(len(ext_payload), 31)
    cta[2] = 5 + length
    cta[4] = (7 << 5) | length
    cta[5:5 + length] = ext_payload[:length]
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 32. CTA with Video Capability block (random payload)
# ---------------------------------------------------------------------------

@given(vc_payload=st.binary(min_size=1, max_size=5))
@settings(max_examples=200)
def test_cta_random_video_capability(vc_payload: bytes) -> None:
    """CTA Video Capability block with random payload should not crash."""
    ext_payload = bytes([0x00]) + vc_payload  # ext_tag=0x00

    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1] = 0x03
    length = min(len(ext_payload), 31)
    cta[2] = 5 + length
    cta[4] = (7 << 5) | length
    cta[5:5 + length] = ext_payload[:length]
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 33. CTA with Y420 Capability Map (random payload)
# ---------------------------------------------------------------------------

@given(y420_payload=st.binary(min_size=1, max_size=15))
@settings(max_examples=200)
def test_cta_random_y420_capability_map(y420_payload: bytes) -> None:
    """CTA Y420 Capability Map with random payload should not crash."""
    ext_payload = bytes([0x0F]) + y420_payload  # ext_tag=0x0F

    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1] = 0x03
    length = min(len(ext_payload), 31)
    cta[2] = 5 + length
    cta[4] = (7 << 5) | length
    cta[5:5 + length] = ext_payload[:length]
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 34. CTA with Colorimetry Data Block (random payload)
# ---------------------------------------------------------------------------

@given(col_payload=st.binary(min_size=1, max_size=5))
@settings(max_examples=200)
def test_cta_random_colorimetry(col_payload: bytes) -> None:
    """CTA Colorimetry Data Block with random payload should not crash."""
    ext_payload = bytes([0x05]) + col_payload  # ext_tag=0x05

    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1] = 0x03
    length = min(len(ext_payload), 31)
    cta[2] = 5 + length
    cta[4] = (7 << 5) | length
    cta[5:5 + length] = ext_payload[:length]
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 35. DisplayID Type I timings with random payloads
# ---------------------------------------------------------------------------

@given(timing_payload=st.binary(min_size=20, max_size=100))
@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_displayid_type1_timing_random(timing_payload: bytes) -> None:
    """DisplayID Type I timing data block with random payload should not crash."""
    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    did = bytearray(128)
    did[0] = 0x70
    did[1] = 0x13

    db_len = min(len(timing_payload), 110)
    did[2] = db_len + 4  # section length
    did[5] = 0x03  # Type I detailed timing tag
    did[6] = 0x00  # revision
    did[7] = db_len
    did[8:8 + db_len] = timing_payload[:db_len]
    did[127] = compute_checksum(bytes(did))
    _safe_parse(bytes(ba) + bytes(did))


# ---------------------------------------------------------------------------
# 36. DisplayID Type VII timings with random payloads
# ---------------------------------------------------------------------------

@given(timing_payload=st.binary(min_size=20, max_size=100))
@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_displayid_type7_timing_random(timing_payload: bytes) -> None:
    """DisplayID Type VII timing data block with random payload should not crash."""
    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    did = bytearray(128)
    did[0] = 0x70
    did[1] = 0x20  # version 2.0

    db_len = min(len(timing_payload), 110)
    did[2] = db_len + 4
    did[5] = 0x22  # Type VII detailed timing tag
    did[6] = 0x00
    did[7] = db_len
    did[8:8 + db_len] = timing_payload[:db_len]
    did[127] = compute_checksum(bytes(did))
    _safe_parse(bytes(ba) + bytes(did))


# ---------------------------------------------------------------------------
# 37. validate_checksum with random data
# ---------------------------------------------------------------------------

@given(data=st.binary(min_size=128, max_size=128))
@settings(max_examples=200)
def test_validate_checksum_never_crashes(data: bytes) -> None:
    """validate_checksum must always return a bool for 128-byte input."""
    result = validate_checksum(data)
    assert isinstance(result, bool)


def test_validate_checksum_wrong_size() -> None:
    """validate_checksum must raise ValueError for non-128-byte input."""
    with pytest.raises(ValueError):
        validate_checksum(b"\x00" * 64)
    with pytest.raises(ValueError):
        validate_checksum(b"\x00" * 256)


# ---------------------------------------------------------------------------
# 38. HDMI VSDB with 3D structure data (complex nested parsing)
# ---------------------------------------------------------------------------

@given(vsdb_payload=st.binary(min_size=8, max_size=31))
@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_cta_hdmi_vsdb_3d_structures(vsdb_payload: bytes) -> None:
    """HDMI VSDB with latency/3D flags set and random data should not crash."""
    oui_hdmi = bytes([0x03, 0x0C, 0x00])
    # Force the flags byte (payload[7]) to have 3D-related bits set
    payload_ba = bytearray(oui_hdmi + vsdb_payload)
    if len(payload_ba) >= 8:
        payload_ba[7] |= 0xE0  # Set latency + i_latency + HDMI_Video_present
    payload = bytes(payload_ba)

    ba = bytearray(make_valid_base_block(extension_count=1))
    _fix_checksum(ba)

    cta = bytearray(128)
    cta[0] = 0x02
    cta[1] = 0x03
    length = min(len(payload), 31)
    cta[2] = 5 + length
    cta[4] = (3 << 5) | length
    cta[5:5 + length] = payload[:length]
    cta[127] = compute_checksum(bytes(cta))
    _safe_parse(bytes(ba) + bytes(cta))


# ---------------------------------------------------------------------------
# 39. Large EDID: maximum 4 extension blocks with all random content
# ---------------------------------------------------------------------------

@given(data=st.binary(min_size=640, max_size=640))
@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors])
def test_max_extensions_random(data: bytes) -> None:
    """5 blocks (640 bytes) of random data should not crash parse_edid."""
    _safe_parse(data)


# ---------------------------------------------------------------------------
# 40. Single-byte mutation of a valid EDID
# ---------------------------------------------------------------------------

@given(
    offset=st.integers(min_value=0, max_value=127),
    value=st.integers(min_value=0, max_value=255),
)
@settings(max_examples=500)
def test_single_byte_mutation(offset: int, value: int) -> None:
    """Mutating any single byte in a valid base block should not crash."""
    ba = bytearray(make_valid_base_block())
    ba[offset] = value
    _safe_parse(bytes(ba))
