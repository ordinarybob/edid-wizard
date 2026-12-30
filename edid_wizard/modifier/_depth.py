"""Restrict advertised input-depth declarations without changing panel metadata."""

from __future__ import annotations

from ..layout import Record, cta_collection, cta_records, displayid_records, encode_cta
from ..parser import OUI_HDMI, CtaBlock, DisplayIdBlock, EdidData
from ..parser._cta_aux import HDR10_PREFIX, OUI_UWA
from ..parser.base import _DIGITAL_BIT_DEPTH, _DIGITAL_COLOR_TYPE
from ..parser.cta import (
    HF_FLAGS,
    OUI_AMD,
    OUI_DOLBY,
    _is_microsoft_display_vsdb,
    _parse_dolby_vision_vsvdb,
    _parse_hdmi_vsdb,
    _parse_hf_vsdb,
    forum_version_issue,
)
from ..parser.displayid import _RGB_DEPTHS, _YCC_DEPTHS, validate_displayid_record
from ._common import format_block_label, format_choices, rebind
from ._cta_records import rewrite_collections
from ._refresh import rewrite_displayid
from .base import set_base_features
from .blocks import set_cta_header
from .displayid import set_displayid_parameters
from .hdmi import _bit, _deep_color_payload, _is_forum, hdmi_or_dvi_input

_VENDOR_NAMES: dict[bytes, str] = {
    b"\x03\x0c\x00": "HDMI",
    b"\xd8\x5d\xc4": "HDMI Forum",
    b"\x1a\x00\x00": "AMD FreeSync",
    b"\x46\xd0\x00": "Dolby",
    b"\x8b\x84\x90": "HDR10+",
    OUI_UWA: "UWA / HDR Vivid",
    b"\x5c\x12\xca": "Microsoft",
    b"\xfb\xbb\x1a": "UHD Alliance",
    b"\x4b\x04\x00": "NVIDIA",
    b"\xfa\x10\x00": "Apple",
    b"\x6e\x0c\x00": "ASUS",
    b"\xb9\x14\x00": "MStar",
    b"\x47\xe0\x00": "InFocus",
    b"\xfa\x12\x00": "THX",
}
_INTERFACE_FIELDS: tuple[tuple[str, tuple[int, ...]], ...] = (
    ("RGB", _RGB_DEPTHS),
    ("YCbCr 4:4:4", _RGB_DEPTHS),
    ("YCbCr 4:2:2", _YCC_DEPTHS),
    ("YCbCr 4:2:0", _YCC_DEPTHS),
)


def _vendor_label(oui: bytes) -> str:
    if len(oui) < 3:
        return "missing OUI"
    prefix = oui[:3]
    text = prefix[::-1].hex("-").upper()
    name = _VENDOR_NAMES.get(prefix)
    return f"{name} (OUI {text})" if name else f"OUI {text}"


def _record_location(ext_index: int, ext_tag: int, row_index: int, offset: int, *, nested: bool = False) -> str:
    prefix = "nested " if nested else ""
    return f"{format_block_label(ext_index, ext_tag)}, {prefix}record {row_index + 1} (byte {offset})"


def six_bpc_restriction(edid: EdidData) -> str | None:
    """Explain interface-level barriers before offering a six-bit limit."""
    cta_blocks = [format_block_label(e.index, e.tag) for e in edid.extensions if e.tag == 2]
    if cta_blocks:
        return (
            f"Cannot limit a display with {format_choices(cta_blocks)} to less than 8 bits per component. "
            "Choose 8 bpc or higher."
        )
    if interface := hdmi_or_dvi_input(edid):
        return f"{interface} requires at least 8 bits per component. Choose 8 bpc or higher."
    if edid.base.features and edid.base.features.video_input.bit_depth:
        return None
    for ext in edid.extensions:
        block = ext.decoded
        if isinstance(block, DisplayIdBlock) and (
            block.display_params and block.display_params.color_depth
            or block.interface_features and block.interface_features.rgb
        ):
            return None
    return (
        "Cannot verify a 6-bit limit without an explicit digital input depth. "
        "Set an input depth in Base EDID or DisplayID, or choose 8 bpc or higher."
    )


def _interface(r: Record, maximum: int, *, location: str = "") -> bytes:
    where = f"{location}: " if location else ""
    if r.tag in (0x7E, 0x7F):
        vendor = _vendor_label(r.payload[:3])
        raise ValueError(
            f"{where}Cannot verify the input depth of DisplayID vendor-specific record 0x{r.tag:02X} "
            f"({vendor}, {len(r.payload)} bytes). Remove this vendor record or keep the current input depth."
        )
    if r.tag not in (0x0F, 0x26):
        if r.tag == 1:
            validate_displayid_record(r, content=True)
        return r.payload
    validate_displayid_record(r, content=True)
    data = bytearray(r.payload)
    # Both Display Interface and Display Interface Features have individual
    # bitmaps for RGB, 4:4:4 and 4:2:2. Only the latter also defines 4:2:0.
    count = 4 if r.tag == 0x26 else 3
    start = 2 if r.tag == 0x0F else 0
    for pos, (fmt_name, depths) in enumerate(_INTERFACE_FIELDS[:count], start):
        raw_bits = data[pos]
        reserved = raw_bits >> len(depths)
        if reserved:
            raise ValueError(
                f"{where}Reserved DisplayID interface depth bits (0x{reserved:X} in byte 0x{raw_bits:02X}) "
                f"for {fmt_name} prevent a verified {maximum}-bit limit. Clear the reserved bits first."
            )
        mask = sum(1 << i for i, bpc in enumerate(depths) if bpc <= maximum)
        if raw_bits and not raw_bits & mask:
            listed = [bpc for i, bpc in enumerate(depths) if raw_bits & (1 << i)]
            lowest = min(listed)
            raise ValueError(
                f"{where}No advertised DisplayID depth remains for {fmt_name} at {maximum} bpc "
                f"(advertised: {format_choices(f'{b} bpc' for b in listed)}). "
                f"Choose at least {lowest} bpc or remove {fmt_name} support from this record."
            )
        data[pos] &= mask
    return bytes(data)


def _cta(r: Record, maximum: int, remove_dolby: bool, *, location: str = "") -> bytes | None:
    where = f"{location}: " if location else ""
    p = r.payload
    if r.tag == 3 and p.startswith(OUI_HDMI):
        block = _parse_hdmi_vsdb(p)
        remaining = (
            maximum >= 10 and block.dc_30bit or maximum >= 12 and block.dc_36bit or maximum >= 16 and block.dc_48bit
        )
        return encode_cta(
            3,
            _deep_color_payload(
                p,
                dc_30bit=block.dc_30bit and maximum >= 10,
                dc_36bit=block.dc_36bit and maximum >= 12,
                dc_48bit=block.dc_48bit and maximum >= 16,
                dc_y444=block.dc_y444 and remaining,
            ),
        )
    if _is_forum(r):
        version = _parse_hf_vsdb(p).version
        if issue := forum_version_issue(version):
            raise ValueError(
                f"{where}Cannot verify input depth for HDMI Forum block version {version}. "
                f"{issue} Repair the HDMI Forum block version before limiting color depth."
            )
        data = bytearray(p)
        for depth in (10, 12, 16):
            if depth > maximum:
                _bit(data, *HF_FLAGS[f"dc_420_{depth * 3}bit"], False)
                _bit(data, *HF_FLAGS[f"dsc_{depth}bpc"], False)
        return encode_cta(r.tag, bytes(data))
    if r.tag == 7 and p.startswith(b"\x01" + OUI_DOLBY):
        if remove_dolby:
            return None
        dolby = _parse_dolby_vision_vsvdb(p[1:])
        if not dolby.profile or dolby.issues:
            detail = "; ".join(dolby.issues) if dolby.issues else "unrecognized or incomplete Dolby Vision profile"
            raise ValueError(
                f"{where}Cannot verify the input depth of a malformed Dolby Vision block ({detail}). "
                "Repair this block or select \"Remove Dolby Vision from this EDID\" "
                "(HDR10 and HLG metadata stay intact)."
            )
        if maximum < 12:
            raise ValueError(
                f"{where}Dolby Vision requires 12-bit input depth, which cannot be guaranteed under a "
                f"{maximum}-bit cap. Select \"Remove Dolby Vision from this EDID\" to proceed "
                "(HDR10 and HLG metadata stay intact), or choose 12 bpc or higher."
            )
    elif r.tag == 7 and p.startswith(HDR10_PREFIX):
        # HDR10+ carries dynamic tone-mapping metadata without constraining input bit depth.
        return r.wire
    elif r.tag == 7 and p.startswith(b"\x01" + OUI_UWA):
        # HDR Vivid (UWA) carries dynamic HDR metadata without constraining input bit depth.
        return r.wire
    elif r.tag == 3 and _is_microsoft_display_vsdb(p):
        # Microsoft display usage VSDB carries no input bit-depth cap.
        return r.wire
    elif r.tag == 3 and p.startswith(b"\x5c\x12\xca"):
        ver = p[3] if len(p) > 3 else None
        raise ValueError(
            f"{where}Unrecognized Microsoft display VSDB layout ({_vendor_label(p[:3])}, "
            f"{len(p)} bytes, version {ver!r}; expected 21 bytes, version 1–3). "
            "Repair or remove this block before limiting color depth."
        )
    elif r.tag == 7 and p[0] == 2:
        # CTA VESA Display Device Data Block. Only the interface nibble
        # limits input depth. The low nibble is the physical display depth.
        if len(p) != 31:
            raise ValueError(
                f"{where}Invalid VESA Display Device Data Block length: got {len(p)} bytes "
                "(expected 31 bytes including extended tag 0x02). "
                "Repair or remove this block before limiting color depth."
            )
        data = bytearray(p)
        pos = 1 + 0x13
        if data[pos] >> 4 >= maximum:
            data[pos] = ((maximum - 1) << 4) | (data[pos] & 15)
        return encode_cta(7, bytes(data))
    elif (r.tag == 3 and not p.startswith(OUI_AMD)) or (r.tag == 7 and p[0] == 1):
        oui = p[1:4] if r.tag == 7 else p[:3]
        kind = "video block (VSVDB)" if r.tag == 7 else "data block (VSDB)"
        raise ValueError(
            f"{where}Cannot verify the input depth of an unknown vendor-specific {kind} "
            f"({_vendor_label(oui)}, {len(p)} bytes). Remove this vendor block or keep the current input depth."
        )
    return r.wire


def _validate_extension_records(edid: EdidData, maximum: int, remove_dolby: bool) -> None:
    """Validate every record with physical block and record context before mutating bytes."""
    for ext in edid.extensions:
        if ext.tag == 2 and ext.raw[1] >= 3:
            for row, r in enumerate(cta_records(ext.raw)):
                _cta(r, maximum, remove_dolby, location=_record_location(ext.index, ext.tag, row, r.offset))
        elif ext.tag == 0x70:
            for row, r in enumerate(displayid_records(ext.raw)):
                loc = _record_location(ext.index, ext.tag, row, r.offset)
                if r.tag == 0x81:
                    for sub, child in enumerate(cta_collection(r.payload, 0, len(r.payload))):
                        sub_loc = _record_location(ext.index, ext.tag, sub, r.offset + 3 + child.offset, nested=True)
                        _cta(child, maximum, remove_dolby, location=sub_loc)
                else:
                    _interface(r, maximum, location=loc)


def restrict_depth(edid: EdidData, maximum: int, remove_dolby: bool) -> EdidData:
    features = edid.base.features
    if not features or not features.video_input.is_digital:
        raise ValueError("Digital input depth requires a digital display (Base EDID byte 20 bit 7 must be set).")
    if maximum < 8 and (reason := six_bpc_restriction(edid)):
        raise ValueError(reason)
    if edid.base.edid_revision == 4:
        depth = features.video_input.bit_depth
        if depth is None:
            raw_code = (edid.raw[20] >> 4) & 7
            raise ValueError(
                f"Base EDID byte 20 bits 6:4 specify a reserved input depth (code {raw_code}) "
                "that cannot be limited safely. Set a defined bit depth in Base EDID first."
            )
    _validate_extension_records(edid, maximum, remove_dolby)
    if edid.base.edid_revision == 4:
        depth = features.video_input.bit_depth
        assert depth is not None
        code = next(k for k, value in _DIGITAL_BIT_DEPTH.items() if value == maximum)
        color = next(k for k, name in _DIGITAL_COLOR_TYPE.items() if name == features.color_type)
        remove_422 = maximum < 12 and bool(color & 2)
        set_depth = depth > maximum or (depth == 0 and maximum <= 8)
        if set_depth or remove_422:
            edid = set_base_features(
                edid,
                digital_bit_depth=code if set_depth else None,
                color_type=color & ~2 if remove_422 else None,
            )

    # The field setters temporarily select their own physical sections.
    before = edid
    for ext in edid.extensions:
        block = ext.decoded
        if isinstance(block, DisplayIdBlock) and block.display_params:
            if (block.display_params.color_depth or 0) > maximum:
                edid = set_displayid_parameters(edid.with_extension(ext.index), color_depth=maximum)
        elif isinstance(block, CtaBlock) and block.ycbcr422 and maximum < 12:
            # HDMI 4:2:2 can carry 12-bit samples independently of Deep Color.
            edid = set_cta_header(edid.with_extension(ext.index), ycbcr422=False)

    if before is not edid:
        edid = rebind(before, edid)
    edid = rewrite_displayid(edid, lambda r: _interface(r, maximum))
    return rewrite_collections(edid, lambda r: _cta(r, maximum, remove_dolby))
