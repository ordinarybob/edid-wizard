"""CTA-861-I §7.5.9 and vendor metadata.

Wire fields for HDR10+ and Dolby audio cross-checked against edid-decode
(v4l-utils 1.32.0), cta_hdr10plus and cta_dolby_audio. Unspecified vendor
bits and tail bytes are retained on edit.
"""

from __future__ import annotations

from .models import DolbyAudio, Hdr10Plus, InfoFrameBlock, ProductInformation

HDR10_PREFIX = b"\x01\x8b\x84\x90"
OUI_UWA = b"\x03\x75\x04"
DOLBY_AUDIO_PREFIX = b"\x11\x46\xd0\0"


def parse_product_information(data: bytes) -> ProductInformation:
    """Read a CTA-861.7 PIDB after its extended tag. Retain damaged records for repair."""
    if len(data) < 3:
        return ProductInformation(None, issue="Truncated CTA product information identifier")
    identifier = data[2::-1].hex("-").upper()
    if len(data) == 3:
        return ProductInformation(identifier)
    version = data[3]
    if version:
        return ProductInformation(identifier, version)
    if len(data) > 29 or not data[4:].isascii():
        return ProductInformation(identifier, 0, issue="CTA product name requires at most 25 seven-bit ASCII bytes")
    return ProductInformation(identifier, 0, data[4:].decode("ascii") or None)


def parse_hdr10_plus(data: bytes) -> Hdr10Plus:
    if not data:
        raise ValueError("HDR10+ vendor block requires a version and luminance byte")
    return Hdr10Plus(data[0] & 3, data[0] >> 2 & 3, data[0] >> 4, data[1:])


def parse_dolby_audio(data: bytes) -> DolbyAudio:
    if len(data) < 2:
        raise ValueError("Dolby vendor audio block requires two capability bytes")
    flags = data[0]
    return DolbyAudio(
        1 + (flags & 7), bool(flags & 128), bool(flags & 64), bool(flags & 32),
        bool(flags & 16), bool(data[1] & 1), data[2:],
    )


def parse_infoframes(data: bytes) -> InfoFrameBlock:
    """Read the processing header and all priority descriptors, including vendor extensions."""
    if len(data) < 2 or data[0] & 31:
        raise ValueError("Invalid InfoFrame processing header")
    pos = 2 + (data[0] >> 5)
    if pos > len(data):
        raise ValueError("Truncated InfoFrame processing descriptor")
    result = InfoFrameBlock(data[1], [], data[2:pos])
    while pos < len(data):
        code, size = data[pos] & 31, data[pos] >> 5
        pos += 1
        if not code:
            raise ValueError("An InfoFrame type cannot be zero")
        end = pos + size + (3 if code == 1 else 0)
        if end > len(data):
            raise ValueError("Truncated short InfoFrame descriptor")
        oui = None
        if code == 1:
            oui = int.from_bytes(data[pos:pos + 3], "little")
            pos += 3
        result.descriptors.append((code, oui, data[pos:end]))
        pos = end
    return result
