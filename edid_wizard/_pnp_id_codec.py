"""Shared PNP (Plug-and-Play) manufacturer ID codec.

EDID stores a 3-letter manufacturer code in 2 bytes (big-endian) using
5 bits per letter, with 'A'=1..'Z'=26.

Bit layout (combined 16-bit value, b0 = high byte, b1 = low byte):

    bit 15      : reserved 0
    bits 14-10  : letter 1 (5 bits, 'A'=1)
    bits 9-5    : letter 2
    bits 4-0    : letter 3
"""

from __future__ import annotations

_LETTER_OFFSET = 0x40  # ord('A') - 1; letters use 1..26 range
_PNP_ID_LENGTH = 3


def encode_pnp_id(letters: str, *, allow_nonletters: bool = False) -> bytes:
    """Encode three uppercase PNP letters or, for a CRU draft, their raw five-bit codes."""
    if type(allow_nonletters) is not bool:
        raise ValueError("allow_nonletters must be a boolean")
    if len(letters) != _PNP_ID_LENGTH:
        raise ValueError(
            f"PNP ID must be exactly {_PNP_ID_LENGTH} characters (for example 'GSM'), "
            f"got {len(letters)} ({letters!r})"
        )
    if allow_nonletters:
        if not all("@" <= c <= "_" for c in letters):
            raise ValueError(
                "CRU manufacturer codes must use uppercase A-Z or symbols @ [ \\ ] ^ _ "
                f"(ASCII range '@' through '_'; for example 'GSM'), got {letters!r}"
            )
    elif not all("A" <= c <= "Z" for c in letters):
        upper = letters.upper()
        hint = (
            f"; try uppercase {upper!r}"
            if letters.isalpha() and upper != letters and all("A" <= c <= "Z" for c in upper)
            else ""
        )
        raise ValueError(
            f"PNP ID must contain only uppercase A-Z letters (for example 'GSM'), "
            f"got {letters!r}{hint}"
        )

    c1 = ord(letters[0]) - _LETTER_OFFSET
    c2 = ord(letters[1]) - _LETTER_OFFSET
    c3 = ord(letters[2]) - _LETTER_OFFSET
    combined = (c1 << 10) | (c2 << 5) | c3
    return bytes(((combined >> 8) & 0xFF, combined & 0xFF))


def decode_pnp_id(data: bytes) -> str:
    """Decode 2 PNP-ID bytes into a 3-character manufacturer code.

    Each 5-bit letter field is mapped via ``chr(0x40 + code)``. Codes
    1..26 yield ``'A'..'Z'``; code 0 yields ``'@'`` (the EDID spec uses
    1..26, but real-world / synthetic fixtures may contain 0 fields, so
    this decoder is permissive and passes the value through).

    Raises:
        ValueError: if *data* is not exactly 2 bytes.
    """
    if len(data) != 2:
        raise ValueError(
            f"PNP ID data must be exactly 2 bytes, got {len(data)}"
        )

    b0, b1 = data[0], data[1]
    combined = (b0 << 8) | b1
    c1 = (combined >> 10) & 0x1F
    c2 = (combined >> 5) & 0x1F
    c3 = combined & 0x1F
    return (
        chr(_LETTER_OFFSET + c1)
        + chr(_LETTER_OFFSET + c2)
        + chr(_LETTER_OFFSET + c3)
    )
