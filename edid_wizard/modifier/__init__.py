"""
EDID modifier package — modify EDID parameters and recalculate checksums.

Safety invariants enforced:
  - Structural Integrity: block length always remains 128 bytes
  - Bandwidth Validation: FRL selectors checked against the HDMI rate table
  - Defense in Depth: checksum recalculated and validated after every change
  - Write Safety: this module never writes to hardware or files
"""

# Re-export all public functions to preserve the existing API.
# External code can continue to use:
#   from edid_wizard.modifier import set_max_frl_rate, serialize, ...

from ..video_formats import set_video_formats
from ._common import EdidData, quantize_displayid_luminance, recalculate_checksum
from .base import (  # noqa: F401
    remove_display_descriptor,
    set_base_features,
    set_chromaticity,
    set_cvt_timings,
    set_display_color_management,
    set_display_range_limits,
    set_display_text,
    set_established_timings,
    set_established_timings_iii,
    set_manufacturer_id,
    set_model_code,
    set_monitor_name,
    set_monitor_serial,
    set_property_inclusion,
    set_serial_number,
    set_standard_timings,
)
from .blocks import (
    add_extension,
    edit_record,
    move_extension,
    remove_extension,
    set_block_map,
    set_cta_header,
    set_extension_override,
)
from .cta import (  # noqa: F401
    add_audio_format,
    add_video_mode,
    move_audio_format,
    move_cta_timing,
    move_video_encoding,
    move_video_mode,
    remove_audio_format,
    remove_cta_timing,
    remove_video_mode,
    set_audio_format,
    set_colorimetry,
    set_cta_type7,
    set_cta_type8,
    set_cta_type10,
    set_display_device,
    set_display_transfer,
    set_dolby_audio,
    set_hdmi_audio,
    set_hdr10_plus,
    set_hdr_dynamic,
    set_hdr_static,
    set_infoframes,
    set_native_video_resolution,
    set_room_configuration,
    set_speaker_allocation,
    set_speaker_locations,
    set_video_capability,
    set_video_mode,
    set_video_preferences,
    set_y420_capability_map,
    set_y420_video_modes,
)
from .displayid import (  # noqa: F401
    add_displayid_timing,
    move_displayid_descriptor,
    move_displayid_timing,
    remove_displayid_descriptor,
    remove_displayid_timing,
    set_displayid_adaptive_sync,
    set_displayid_brightness,
    set_displayid_codes,
    set_displayid_compact_timing,
    set_displayid_formula,
    set_displayid_interface,
    set_displayid_parameters,
    set_displayid_product_identity,
    set_displayid_product_type,
    set_displayid_range,
    set_displayid_tiled_topology,
    set_displayid_timing,
)
from .dtd import (  # noqa: F401
    add_detailed_timing,
    add_resolution_preset,
    move_detailed_timing,
    remove_detailed_timing,
    set_detailed_timing,
)
from .goals import (
    cap_refresh,
    limit_color_depth,
    set_vrr_goal,
)
from .hdmi import (  # noqa: F401
    add_hdmi_forum,
    add_hdmi_support,
    set_allm,
    set_dolby_vision,
    set_dsc_1p2,
    set_dsc_frl_rate,
    set_dsc_max_chunk_bytes,
    set_dsc_max_slices,
    set_fapa,
    set_freesync_range,
    set_hdmi_3d,
    set_hdmi_content_types,
    set_hdmi_deep_color,
    set_hdmi_forum_features,
    set_hdmi_latency,
    set_hdmi_physical_address,
    set_hdmi_tmds_clock,
    set_hdmi_vics,
    set_max_frl_rate,
    set_max_tmds_character_rate,
    set_vrr_range,
    validate_frl_rate,
)
from .lists import edit_list
from .localized import add_localized_table, remove_localized_table, set_localized_strings
from .probe import (
    force_rgb_444,
    remove_hdr_vendor_block,
    strip_audio_for_bandwidth,
    unlock_color_depth,
)
from .program import (
    PlannedTiming,
    plan_timing,
    program_timing,
)
from .transfer import (
    copy_extension,
    copy_resolutions,
)

__all__: list[str] = [
    "add_localized_table",
    "remove_localized_table",
    "set_localized_strings",
    "remove_displayid_descriptor",
    "move_displayid_descriptor",
    "set_displayid_compact_timing",
    "set_displayid_formula",
    "set_displayid_adaptive_sync",
    "set_displayid_range",
    "set_displayid_interface",
    "set_display_transfer",
    "set_display_device",
    "set_dolby_audio",
    "set_hdr10_plus",
    "set_infoframes",
    "limit_color_depth",
    "force_rgb_444",
    "unlock_color_depth",
    "remove_hdr_vendor_block",
    "strip_audio_for_bandwidth",
    "set_vrr_goal",
    "cap_refresh",
    "copy_extension",
    "copy_resolutions",
    "remove_cta_timing",
    "move_cta_timing",
    "set_cta_type10",
    "set_cta_type8",
    "set_cta_type7",
    "set_block_map",
    "set_hdr_dynamic",
    "set_y420_video_modes",
    "set_y420_capability_map",
    "set_video_preferences",
    "set_native_video_resolution",
    "set_video_mode",
    "move_video_encoding",
    "move_video_mode",
    "set_speaker_locations",
    "set_room_configuration",
    "set_hdmi_audio",
    "set_audio_format",
    "move_audio_format",
    "set_dolby_vision",
    "set_freesync_range",
    "set_hdmi_3d",
    "set_hdmi_vics",
    "set_hdmi_forum_features",
    "add_hdmi_forum",
    "add_hdmi_support",
    "set_displayid_product_type",
    "set_displayid_codes",
    "set_displayid_tiled_topology",
    "set_displayid_parameters",
    "set_displayid_brightness",
    "move_displayid_timing",
    "remove_displayid_timing",
    "add_displayid_timing",
    "PlannedTiming",
    "plan_timing",
    "program_timing",
    "remove_display_descriptor",
    "set_cvt_timings",
    "set_established_timings_iii",
    "set_monitor_serial",
    "set_property_inclusion",
    "set_display_color_management",
    "set_display_text",
    "EdidData",
    "set_video_formats",
    "add_extension",
    "edit_record",
    "edit_list",
    "move_extension",
    "move_detailed_timing",
    "remove_extension",
    "set_cta_header",
    "set_extension_override",
    "add_audio_format",
    "add_detailed_timing",
    "add_resolution_preset",
    "add_video_mode",
    "insert_cta_block",
    "quantize_displayid_luminance",
    "recalculate_checksum",
    "remove_audio_format",
    "remove_detailed_timing",
    "remove_video_mode",
    "serialize",
    "set_allm",
    "set_base_features",
    "set_chromaticity",
    "set_colorimetry",
    "set_detailed_timing",
    "set_display_range_limits",
    "set_displayid_product_identity",
    "set_displayid_timing",
    "set_dsc_1p2",
    "set_dsc_frl_rate",
    "set_dsc_max_chunk_bytes",
    "set_dsc_max_slices",
    "set_established_timings",
    "set_fapa",
    "set_hdmi_content_types",
    "set_hdmi_deep_color",
    "set_hdmi_latency",
    "set_hdmi_physical_address",
    "set_hdmi_tmds_clock",
    "set_hdr_static",
    "set_manufacturer_id",
    "set_max_frl_rate",
    "set_max_tmds_character_rate",
    "set_model_code",
    "set_monitor_name",
    "set_serial_number",
    "set_speaker_allocation",
    "set_standard_timings",
    "set_video_capability",
    "set_vrr_range",
    "validate_frl_rate",
]


def insert_cta_block(edid: EdidData) -> EdidData:
    """
    Insert a minimal CTA-861 extension before DisplayID or at the end.

    The new CTA block has revision 3, no data blocks, and no DTDs.
    """
    if any(ext.tag == 2 for ext in edid.extensions):
        raise ValueError("EDID already has a CTA block")

    return add_extension(edid, "cta")


def serialize(edid: EdidData) -> bytes:
    """
    Return the raw binary representation of an EdidData.

    Round-trip contract: serialize(parse_edid(data)) == data
    """
    return edid.raw
