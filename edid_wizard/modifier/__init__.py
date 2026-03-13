"""
EDID modifier package — modify EDID parameters and recalculate checksums.

Safety invariants enforced:
  - Structural Integrity: block length always remains 128 bytes
  - Bandwidth Validation: FRL rate range checked (0-6)
  - Defense in Depth: checksum recalculated and validated after every change
  - Write Safety: this module never writes to hardware or files
"""

# Re-export all public functions to preserve the existing API.
# External code can continue to use:
#   from edid_wizard.modifier import set_max_frl_rate, serialize, ...

from ._common import (  # noqa: F401
    BLOCK_SIZE as _BLOCK_SIZE,
)
from ._common import (
    EdidData,
    recalculate_checksum,
)
from ._common import (
    compute_checksum as _compute_checksum,
)
from ._common import (
    parse_edid as _parse_edid,
)
from .base import (  # noqa: F401
    set_base_features,
    set_chromaticity,
    set_display_range_limits,
    set_established_timings,
    set_manufacturer_id,
    set_model_code,
    set_monitor_name,
    set_serial_number,
    set_standard_timings,
)
from .cta import (  # noqa: F401
    add_audio_format,
    add_video_mode,
    remove_audio_format,
    remove_video_mode,
    set_colorimetry,
    set_hdr_static,
    set_speaker_allocation,
    set_video_capability,
)
from .displayid import (  # noqa: F401
    set_displayid_product_identity,
    set_displayid_timing,
)
from .dtd import (  # noqa: F401
    add_detailed_timing,
    add_resolution_preset,
    remove_detailed_timing,
    set_detailed_timing,
)
from .hdmi import (  # noqa: F401
    set_allm,
    set_dsc_1p2,
    set_dsc_frl_rate,
    set_dsc_max_chunk_bytes,
    set_dsc_max_slices,
    set_fapa,
    set_hdmi_content_types,
    set_hdmi_deep_color,
    set_hdmi_latency,
    set_hdmi_physical_address,
    set_hdmi_tmds_clock,
    set_max_frl_rate,
    set_max_tmds_character_rate,
    set_vrr_range,
    validate_frl_rate,
)


def insert_cta_block(edid: EdidData) -> EdidData:
    """
    Return a new EdidData with a minimal CTA-861 extension block appended.

    The new CTA block has revision 3, no data blocks, and no DTDs.
    """
    if edid.cta is not None:
        raise ValueError("EDID already has a CTA block")

    cta_ba = bytearray(_BLOCK_SIZE)
    cta_ba[0] = 0x02
    cta_ba[1] = 0x03
    cta_ba[2] = 0x04
    cta_ba[3] = 0x00
    cta_ba[127] = _compute_checksum(bytes(cta_ba))
    new_cta_raw = bytes(cta_ba)

    base_ba = bytearray(edid.raw[:_BLOCK_SIZE])
    base_ba[126] += 1
    new_base_raw = recalculate_checksum(bytes(base_ba))

    raw = new_base_raw + edid.raw[_BLOCK_SIZE:] + new_cta_raw
    return _parse_edid(raw)


def serialize(edid: EdidData) -> bytes:
    """
    Return the raw binary representation of an EdidData.

    Round-trip contract: serialize(parse_edid(data)) == data
    """
    return edid.raw
