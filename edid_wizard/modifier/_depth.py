"""Restrict advertised input-depth declarations without changing panel metadata."""

from __future__ import annotations

from ..layout import Record, encode_cta
from ..parser import OUI_HDMI, CtaBlock, DisplayIdBlock, EdidData
from ..parser.base import _DIGITAL_BIT_DEPTH, _DIGITAL_COLOR_TYPE
from ..parser.cta import (
    HF_FLAGS,
    OUI_AMD,
    OUI_DOLBY,
    _parse_dolby_vision_vsvdb,
    _parse_hdmi_vsdb,
    _parse_hf_vsdb,
    forum_version_issue,
)
from ..parser.displayid import _RGB_DEPTHS, _YCC_DEPTHS, validate_displayid_record
from ._common import rebind
from ._cta_records import rewrite_collections
from ._refresh import rewrite_displayid
from .base import set_base_features
from .blocks import set_cta_header
from .displayid import set_displayid_parameters
from .hdmi import _bit, _deep_color_payload, _is_forum, hdmi_or_dvi_input


def six_bpc_restriction(edid: EdidData) -> str | None:
    """Explain interface-level barriers before offering a six-bit limit."""
    if any(e.tag == 2 for e in edid.extensions):
        return "Cannot limit a CTA display to less than 8 bits per component"
    if interface := hdmi_or_dvi_input(edid):
        return f"{interface} requires at least 8 bits per component"
    if edid.base.features and edid.base.features.video_input.bit_depth:
        return None
    for ext in edid.extensions:
        block = ext.decoded
        if isinstance(block, DisplayIdBlock) and (
            block.display_params and block.display_params.color_depth
            or block.interface_features and block.interface_features.rgb
        ):
            return None
    return "Cannot verify a 6-bit limit without an explicit digital input depth"


def _interface(r: Record, maximum: int) -> bytes:
    if r.tag in (0x7E, 0x7F):
        raise ValueError("Cannot verify the input depth of a DisplayID vendor-specific record")
    if r.tag not in (0x0F, 0x26):
        if r.tag == 1:
            validate_displayid_record(r, content=True)
        return r.payload
    validate_displayid_record(r, content=True)
    data = bytearray(r.payload)
    # Both Display Interface and Display Interface Features have individual
    # bitmaps for RGB, 4:4:4 and 4:2:2. Only the latter also defines 4:2:0.
    fields = [_RGB_DEPTHS, _RGB_DEPTHS, _YCC_DEPTHS]
    if r.tag == 0x26:
        fields.append(_YCC_DEPTHS)
    for pos, depths in enumerate(fields, 2 if r.tag == 0x0F else 0):
        if data[pos] >> len(depths):
            raise ValueError("Reserved DisplayID interface depth bits prevent a verified limit")
        mask = sum(1 << i for i, bpc in enumerate(depths) if bpc <= maximum)
        if data[pos] and not data[pos] & mask:
            raise ValueError("No advertised DisplayID depth remains for an input color format")
        data[pos] &= mask
    return bytes(data)


def _cta(r: Record, maximum: int, remove_dolby: bool) -> bytes | None:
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
        if issue := forum_version_issue(_parse_hf_vsdb(p).version):
            raise ValueError(f"Cannot verify input depth for this HDMI Forum version. {issue}")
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
        if not dolby.profile or dolby.issues or maximum < 12:
            raise ValueError(
                "Cannot guarantee the requested input depth with Dolby Vision. "
                "Choose remove_dolby_vision explicitly to remove that block."
            )
    elif r.tag == 7 and p[0] == 2:
        # CTA VESA Display Device Data Block. Only the interface nibble
        # limits input depth. The low nibble is the physical display depth.
        if len(p) != 31:
            raise ValueError("Invalid VESA Display Device Data Block length")
        data = bytearray(p)
        pos = 1 + 0x13
        if data[pos] >> 4 >= maximum:
            data[pos] = ((maximum - 1) << 4) | (data[pos] & 15)
        return encode_cta(7, bytes(data))
    elif (r.tag == 3 and not p.startswith(OUI_AMD)) or (r.tag == 7 and p[0] == 1):
        raise ValueError("Cannot verify the input depth of an unknown vendor-specific video block")
    return r.wire


def restrict_depth(edid: EdidData, maximum: int, remove_dolby: bool) -> EdidData:
    features = edid.base.features
    if not features or not features.video_input.is_digital:
        raise ValueError("Digital input depth requires a digital display")
    if maximum < 8 and (reason := six_bpc_restriction(edid)):
        raise ValueError(reason)
    if edid.base.edid_revision == 4:
        depth = features.video_input.bit_depth
        if depth is None:
            raise ValueError("Reserved EDID input depth cannot be limited safely")
        code = next(k for k, value in _DIGITAL_BIT_DEPTH.items() if value == maximum)
        color = next(k for k, name in _DIGITAL_COLOR_TYPE.items() if name == features.color_type)
        remove_422 = maximum < 12 and bool(color & 2)
        if depth > maximum or remove_422:
            edid = set_base_features(
                edid,
                digital_bit_depth=code if depth > maximum else None,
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
