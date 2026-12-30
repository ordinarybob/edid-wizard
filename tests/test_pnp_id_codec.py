"""Tests for the shared PNP ID codec."""

from __future__ import annotations

import itertools

import pytest

from edid_wizard._pnp_id_codec import decode_pnp_id, encode_pnp_id


class TestEncodeKnownValues:
    """Encode produces known 2-byte sequences for representative PNP IDs."""

    def test_gsm(self) -> None:
        # G=7, S=19, M=13 → (7<<10)|(19<<5)|13 = 7789
        assert encode_pnp_id("GSM") == bytes(((7789 >> 8) & 0xFF, 7789 & 0xFF))

    def test_aaa(self) -> None:
        assert encode_pnp_id("AAA") == bytes(((1057 >> 8) & 0xFF, 1057 & 0xFF))

    def test_zzz(self) -> None:
        expected = (26 << 10) | (26 << 5) | 26
        assert encode_pnp_id("ZZZ") == bytes(((expected >> 8) & 0xFF, expected & 0xFF))


class TestDecodeKnownValues:
    def test_gsm(self) -> None:
        assert decode_pnp_id(bytes((0x1E, 0x6D))) == "GSM"

    def test_aaa(self) -> None:
        assert decode_pnp_id(bytes(((1057 >> 8) & 0xFF, 1057 & 0xFF))) == "AAA"

    def test_zzz(self) -> None:
        val = (26 << 10) | (26 << 5) | 26
        assert decode_pnp_id(bytes(((val >> 8) & 0xFF, val & 0xFF))) == "ZZZ"


class TestRoundTrip:
    """Encode → decode round-trips for every triplet of A-Z."""

    @pytest.mark.parametrize(
        "letters",
        ["AAA", "ZZZ", "AZA", "ZAZ", "GSM", "SAM", "DEL", "ACR", "HWP", "NEC"],
    )
    def test_roundtrip_spot(self, letters: str) -> None:
        assert decode_pnp_id(encode_pnp_id(letters)) == letters

    def test_roundtrip_exhaustive(self) -> None:
        """All 26^3 = 17,576 triplets round-trip cleanly."""
        for a, b, c in itertools.product(range(26), repeat=3):
            letters = chr(ord("A") + a) + chr(ord("A") + b) + chr(ord("A") + c)
            assert decode_pnp_id(encode_pnp_id(letters)) == letters

    def test_decode_then_encode_boundary(self) -> None:
        for letters in ("AAA", "ZZZ", "AZA"):
            encoded = encode_pnp_id(letters)
            assert encode_pnp_id(decode_pnp_id(encoded)) == encoded


class TestEncodeValidation:
    def test_cru_codes_require_explicit_consent_and_fit_five_bits(self) -> None:
        with pytest.raises(ValueError, match="allow_nonletters must be a boolean"):
            encode_pnp_id("@A_", allow_nonletters=1)
        assert encode_pnp_id("@A_", allow_nonletters=True) == bytes.fromhex("00 3f")
        for code in ("?AA", "AA`"):
            with pytest.raises(ValueError, match="ASCII range"):
                encode_pnp_id(code, allow_nonletters=True)

    @pytest.mark.parametrize("bad", ["", "A", "AB", "ABCD", "ABCDE"])
    def test_wrong_length(self, bad: str) -> None:
        with pytest.raises(ValueError, match="exactly 3 characters"):
            encode_pnp_id(bad)

    @pytest.mark.parametrize("bad", ["abc", "Abc", "A1B", "A B", "A@B", "AaA"])
    def test_non_uppercase_letters(self, bad: str) -> None:
        with pytest.raises(ValueError, match="uppercase A-Z"):
            encode_pnp_id(bad)

    def test_validation_errors_include_examples_and_case_hints(self) -> None:
        with pytest.raises(ValueError, match=r"GSM.*try uppercase 'LGD'"):
            encode_pnp_id("lgd")
        with pytest.raises(ValueError) as exc_info:
            encode_pnp_id("L!G")
        assert "GSM" in str(exc_info.value) and "try uppercase" not in str(exc_info.value)
        with pytest.raises(ValueError, match="GSM"):
            encode_pnp_id("AB")
        with pytest.raises(ValueError, match=r"uppercase A-Z or symbols @ \[ \\ \] \^ _"):
            encode_pnp_id("L!G", allow_nonletters=True)


class TestDecodeValidation:
    @pytest.mark.parametrize("bad", [b"", b"\x00", b"\x00\x00\x00"])
    def test_wrong_length(self, bad: bytes) -> None:
        with pytest.raises(ValueError, match="exactly 2 bytes"):
            decode_pnp_id(bad)


class TestDecodePermissive:
    """Decoder is permissive: 0-fields yield '@' for compat with synthetic fixtures."""

    def test_all_zero_yields_at_signs(self) -> None:
        assert decode_pnp_id(b"\x00\x00") == "@@@"

    def test_reserved_high_bit_ignored(self) -> None:
        # Bit 15 set: combined=0x8000 → c1=(0x8000>>10)&0x1F=0 (high bit masked out).
        assert decode_pnp_id(b"\x80\x00") == "@@@"
