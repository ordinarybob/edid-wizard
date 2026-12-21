"""VESA Digital Packet Video Link 1.0, §5.2.2, Tables 5-1 through 5-14."""

from ._common import BLOCK_SIZE, validate_checksum
from .models import DpvlBlock

# Table 3-2 uses the same 24 rounded values per decade. Code 255 means
# longer than 1.6 seconds. Section 5.2.2.3.11 recommends polling over USB.
_DELAY_PS = (46, 51, 56, 62, 68, 75, 83, 91, 100, 110, 120, 130,
             150, 160, 180, 200, 220, 240, 260, 290, 320, 350, 380, 420)


def _delay_ps(code: int) -> int | None:
    if not code:
        return 0
    if code == 255:
        return None
    order, step = divmod(code - 1, 24)
    scale: int = 10 ** order
    return _DELAY_PS[step] * scale


def parse_dpvl_block(block: bytes) -> DpvlBlock:
    """Decode DPVL 1.0 capabilities. The transport bounds are not raster mode declarations."""
    if len(block) != BLOCK_SIZE or block[0] != 0x60:
        raise ValueError("Expected one 128-byte DPVL-EXT block")
    if not validate_checksum(block):
        raise ValueError("Invalid DPVL-EXT checksum")
    if block[1:3] != b"\x10\x10":
        raise ValueError("DPVL-EXT requires supported extension and protocol versions (1.0)")
    if block[3] > 2:
        raise ValueError("Undefined DPVL-EXT conformance level")

    def word(offset: int) -> int:
        return block[offset] | block[offset + 1] << 8

    def dimension(offset: int) -> int:
        if not (value := word(offset)):
            raise ValueError(f"Reserved DPVL-EXT dimension at byte 0x{offset:02X}")
        return value + 1

    maximum, minimum = block[8:10]
    if 255 in (minimum, maximum) or maximum and minimum > maximum:
        raise ValueError("Invalid DPVL-EXT native vertical frequency limits")
    vf, vs = divmod(block[12], 16)
    vb, hf = divmod(block[13], 16)
    hs, hb = divmod(block[14], 16)
    if vs > 2 or vb > 5 or not hs:
        raise ValueError("Reserved DPVL-EXT transmission blanking value")

    # A field's byte index is included in the diagnostic even for repeated masks.
    for offset, mask in ((0x0F, 0xE0), (0x15, 0x80), (0x1B, 0xEC), (0x22, 0xE0), (0x24, 0x80), (0x25, 0xFC)):
        if block[offset] & mask:
            raise ValueError(f"Reserved DPVL-EXT bits at byte 0x{offset:02X}")
    # Table 5-2 defines byte order for 16-bit fields only. For the 32-bit
    # Table 5-9 field, Appendix F p. 84 puts the flags at 1Ah. If only 17h
    # is populated, preserve the alternative placement without assuming support.
    first, mid1, mid2, last = block[0x17:0x1B]
    if mid1 or mid2 or (first and last) or any(block[0x3C:0x7F]):
        raise ValueError("Reserved DPVL-EXT packet bits or trailing bytes are nonzero")
    if block[3] < 2 and (first or last):
        raise ValueError("DPVL-EXT optional packets require conformance level 2")

    colors, gamma = word(0x14), word(0x23)
    gamma_bits = (gamma >> 10, gamma >> 5 & 31, gamma & 31)
    if block[0x16] > 16 or max(gamma_bits) > 16:
        raise ValueError("Reserved DPVL-EXT monochrome or gamma table depth")
    scale_in, scale_out = word(0x1E), word(0x20)
    delays = tuple(block[0x26:0x3C])
    return DpvlBlock(
        raw=block, version=block[1], protocol_version=block[2], level=block[3],
        native_width=dimension(6), native_height=dimension(4),
        min_refresh_hz=minimum or None, max_refresh_hz=maximum or None,
        transmission_rate=word(10), porches=(vf, vs, vb, 8 * hf, 8 * hs, 8 * hb),
        control_mask=block[15], buffer_width=dimension(0x10), buffer_height=dimension(0x12),
        color_formats=colors >> 12, rgb_bits=((colors >> 8 & 15) + 1, (colors >> 4 & 15) + 1, (colors & 15) + 1),
        mono_bits=block[0x16], packet_mask=None if first else last, scaling_flags=block[0x1B],
        max_expansion=block[0x1C] + 1, max_shrinkage=block[0x1D] + 1,
        max_input_width=scale_in + 1 if scale_in else None,
        max_output_width=scale_out + 1 if scale_out else None,
        transparency_bits=block[0x22], gamma_bits=gamma_bits, misc_flags=block[0x25],
        delay_indices=delays, delays_ps=tuple(map(_delay_ps, delays)),
    )
