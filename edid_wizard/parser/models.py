"""Data classes for parsed EDID structures."""

from __future__ import annotations

from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Base block models
# ---------------------------------------------------------------------------

@dataclass
class DetailedTiming:
    """EDID Detailed Timing Descriptor."""
    pixel_clock_khz: int
    h_active: int
    h_blanking: int
    v_active: int
    v_blanking: int
    h_front_porch: int
    h_sync_width: int
    v_front_porch: int
    v_sync_width: int
    h_image_size_mm: int
    v_image_size_mm: int
    h_sync_positive: bool
    v_sync_positive: bool
    interlaced: bool


@dataclass
class DisplayRangeLimits:
    """EDID Display Range Limits Descriptor."""
    min_v_rate_hz: int
    max_v_rate_hz: int
    min_h_rate_khz: int
    max_h_rate_khz: int
    max_pixel_clock_mhz: int


@dataclass
class DisplayDescriptor:
    """Generic EDID Display Descriptor."""
    tag: int
    raw: bytes


@dataclass
class VideoInputDefinition:
    """EDID video input definition (byte 20)."""
    is_digital: bool
    bit_depth: int | None
    interface: str | None


@dataclass
class BaseBlockFeatures:
    """EDID base block feature flags (bytes 16-17, 20-24)."""
    video_input: VideoInputDefinition
    screen_width_cm: int
    screen_height_cm: int
    gamma: float | None
    dpms_standby: bool
    dpms_suspend: bool
    dpms_active_off: bool
    color_type: str
    srgb_default: bool
    preferred_timing_native: bool
    continuous_frequency: bool
    manufacture_week: int
    manufacture_year: int


@dataclass
class BaseBlock:
    """Parsed representation of the 128-byte EDID base block."""
    raw: bytes
    manufacturer_id: str
    model_code: int
    serial_number: int
    edid_version: int
    edid_revision: int
    extension_count: int
    checksum: int
    detailed_timings: list[DetailedTiming] = field(default_factory=list)
    monitor_name: str | None = None
    monitor_serial: str | None = None
    display_range_limits: DisplayRangeLimits | None = None
    other_descriptors: list[DisplayDescriptor] = field(default_factory=list)
    features: BaseBlockFeatures | None = None
    established_timings: list[str] = field(default_factory=list)
    standard_timings: list[StandardTiming] = field(default_factory=list)
    chromaticity: Chromaticity | None = None


@dataclass
class StandardTiming:
    """EDID Standard Timing entry (2 bytes each, 8 entries in base block)."""
    h_active: int  # horizontal active pixels
    aspect_ratio: str  # "16:10", "4:3", "5:4", or "16:9"
    refresh_rate: int  # vertical frequency in Hz


@dataclass
class Chromaticity:
    """EDID chromaticity coordinates (base block bytes 25-34)."""
    red_x: float
    red_y: float
    green_x: float
    green_y: float
    blue_x: float
    blue_y: float
    white_x: float
    white_y: float


# ---------------------------------------------------------------------------
# CTA-861 models
# ---------------------------------------------------------------------------

@dataclass
class ShortAudioDescriptor:
    """CTA-861 Short Audio Descriptor."""
    format_code: int
    max_channels: int
    sample_rates_khz: list[int]  # e.g. [32, 44, 48, 96, 192]
    raw: bytes  # full 3-byte SAD for format-dependent data
    max_bitrate_kbps: int | None = None  # for LPCM: bit depth flags; for others: max bitrate
    bit_depths: list[int] = field(default_factory=list)  # LPCM only: [16, 20, 24]


@dataclass
class SpeakerAllocation:
    """CTA-861 Speaker Allocation Data Block."""
    raw_payload: bytes
    fl_fr: bool
    lfe: bool
    fc: bool
    bl_br: bool
    bc: bool
    flc_frc: bool
    rlc_rrc: bool


@dataclass
class VideoCapability:
    """CTA-861 Video Capability Data Block."""
    selectable_ycc_quantization: bool  # QY bit 7
    selectable_rgb_quantization: bool  # QS bit 6
    raw_byte: int
    # CE, IT, PT scan behavior: 0=not supported, 1=always overscanned,
    # 2=always underscanned, 3=supports both
    ce_overunderscan: int = 0
    it_overunderscan: int = 0
    pt_overunderscan: int = 0


@dataclass
class Y420CapabilityMap:
    """CTA-861 YCbCr 4:2:0 Capability Map Data Block."""
    svd_indices: list[int]  # 0-based indices into video_data_block
    raw_payload: bytes


@dataclass
class HdmiVsdb:
    """Parsed HDMI Vendor-Specific Data Block (OUI 00-0C-03)."""
    raw_payload: bytes
    max_tmds_clock_mhz: int
    source_physical_address: str  # e.g. "4.0.0.0"
    dc_30bit: bool
    dc_36bit: bool
    dc_48bit: bool
    dc_y444: bool
    # Content type flags (byte 8 if present)
    content_type_graphics: bool = False
    content_type_photo: bool = False
    content_type_cinema: bool = False
    content_type_game: bool = False
    # Latency fields (bytes 9-12 if present), in ms
    video_latency_ms: int | None = None
    audio_latency_ms: int | None = None
    interlaced_video_latency_ms: int | None = None
    interlaced_audio_latency_ms: int | None = None


@dataclass
class AmdVsdb:
    """AMD FreeSync Vendor-Specific Data Block (OUI 00-00-1A)."""
    raw_payload: bytes
    version: int
    min_refresh_rate_hz: int
    max_refresh_rate_hz: int


@dataclass
class DolbyVisionVsdb:
    """Dolby Vision Vendor-Specific Video Data Block (OUI 00-D0-46)."""
    raw_payload: bytes
    version: int
    profile: DolbyVisionProfile | None = None


@dataclass
class DolbyVisionProfile:
    """Dolby Vision extended profile information."""
    version: int
    supports_global_dimming: bool
    dm_version: int  # DM (display management) version
    backlight_min: int
    backlight_max: int
    target_min_pq: int
    target_max_pq: int
    red_x: int
    red_y: int
    green_x: int
    green_y: int
    blue_x: int
    blue_y: int


@dataclass
class HfVsdb:
    """Parsed HDMI Forum Vendor-Specific Data Block (OUI C4-5D-D8)."""
    raw_payload: bytes
    version: int
    max_tmds_character_rate_mhz: int
    max_frl_rate: int
    vrr_min_hz: int
    vrr_max_hz: int
    vrr_enabled: bool
    dsc_1p2: bool
    scdc_present: bool
    allm: bool = False
    fapa: bool = False
    dsc_max_slices: int = 0
    dsc_max_chunk_bytes: int = 0
    dsc_frl_rate: int = 0  # DSC-specific FRL rate (byte 12, bits 7:4)


@dataclass
class ShortVideoDescriptor:
    """CTA-861 Short Video Descriptor."""
    vic: int
    native: bool


@dataclass
class HdrStaticMetadata:
    """CTA-861 HDR Static Metadata Data Block."""
    eotf_sdr: bool
    eotf_hdr: bool
    eotf_pq: bool
    eotf_hlg: bool
    static_metadata_type1: bool
    max_luminance: int | None = None
    max_frame_avg_luminance: int | None = None
    min_luminance: int | None = None


@dataclass
class ColorimetryData:
    """CTA-861 Colorimetry Data Block."""
    bt2020_rgb: bool
    bt2020_ycc: bool
    dci_p3: bool
    raw_payload: bytes


@dataclass
class HdrDynamicMetadata:
    """CTA-861 HDR Dynamic Metadata Data Block (extended tag 0x07)."""
    supported_types: list[int]  # list of supported HDR dynamic metadata type codes
    raw_payload: bytes


@dataclass
class Cta3dStructure:
    """CTA-861 3D structure from HDMI VSDB or 3D data block."""
    vic_index: int  # index into video_data_block
    structure_type: int  # 3D structure type (0=frame packing, 6=top-bottom, 8=side-by-side)
    detail: int  # sub-sampling detail (for side-by-side half)


@dataclass
class VicResolution:
    """Resolution info for a VIC code."""
    vic: int
    width: int
    height: int
    refresh_hz: float
    interlaced: bool


@dataclass
class CtaBlock:
    """Parsed CTA-861 extension block."""
    raw: bytes
    revision: int
    hdmi_vsdb: HdmiVsdb | None = None
    hf_vsdb: HfVsdb | None = None
    other_vsdbs: list[bytes] = field(default_factory=list)
    video_data_block: list[ShortVideoDescriptor] = field(default_factory=list)
    audio_data_block: list[ShortAudioDescriptor] = field(default_factory=list)
    speaker_allocation: SpeakerAllocation | None = None
    video_capability: VideoCapability | None = None
    y420_capability_map: Y420CapabilityMap | None = None
    amd_vsdb: AmdVsdb | None = None
    dolby_vision_vsdb: DolbyVisionVsdb | None = None
    hdr_static: HdrStaticMetadata | None = None
    hdr_dynamic: HdrDynamicMetadata | None = None
    colorimetry: ColorimetryData | None = None
    detailed_timings: list[DetailedTiming] = field(default_factory=list)
    cta_3d_structures: list[Cta3dStructure] = field(default_factory=list)
    parse_warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# DisplayID models
# ---------------------------------------------------------------------------

@dataclass
class DisplayIdTiming:
    """A single DisplayID detailed timing descriptor."""
    pixel_clock_khz: int
    h_active: int
    h_blank: int
    h_front_porch: int
    h_sync_width: int
    h_sync_positive: bool
    v_active: int
    v_blank: int
    v_front_porch: int
    v_sync_width: int
    v_sync_positive: bool
    interlaced: bool
    preferred: bool


@dataclass
class DisplayIdDataBlock:
    """A single DisplayID data block (generic)."""
    tag: int
    revision: int
    payload: bytes


@dataclass
class DisplayIdProductIdentity:
    """DisplayID Product Identification Data Block (tag 0x00)."""
    manufacturer: str  # 3-letter PNP ID
    product_code: int
    serial_number: int
    model_year: int
    model_string: str


@dataclass
class DisplayIdDisplayParams:
    """DisplayID Display Parameters Data Block (tag 0x01)."""
    h_image_size_um: int  # horizontal image size in micrometers
    v_image_size_um: int  # vertical image size in micrometers
    h_pixel_count: int
    v_pixel_count: int
    feature_bits: int  # raw feature support flags byte
    gamma: float | None  # transfer characteristic gamma, or None
    aspect_ratio: str  # e.g. "16:9"
    color_depth: int  # overall native color bit depth


@dataclass
class DisplayIdInterfaceFeatures:
    """DisplayID Interface Features Data Block (tag 0x05)."""
    interface_type: str  # "HDMI", "DisplayPort", "USB-C", "Thunderbolt", etc.
    audio_support: bool
    color_depth_rgb: int  # bits per color
    color_depth_ycbcr444: int
    color_depth_ycbcr422: int
    raw_payload: bytes


@dataclass
class DisplayIdEotf:
    """DisplayID Transfer Characteristics (EOTF) Data Block (tag 0x0F)."""
    eotf_count: int  # number of EOTF curves
    raw_payload: bytes


@dataclass
class DisplayIdEnumeratedTiming:
    """DisplayID enumerated (Type II/III/IV) timing entry."""
    timing_type: str  # "Type II", "Type III", "Type IV"
    h_active: int
    v_active: int
    refresh_rate: float
    description: str  # e.g. "VESA 1920x1200 RB"


@dataclass
class DisplayIdBlock:
    """A parsed DisplayID extension block."""
    version_major: int
    version_minor: int
    length: int
    product_type: int
    extension_count: int
    data_blocks: list[DisplayIdDataBlock]
    timings: list[DisplayIdTiming]
    raw: bytes
    product_identity: DisplayIdProductIdentity | None = None
    display_params: DisplayIdDisplayParams | None = None
    interface_features: DisplayIdInterfaceFeatures | None = None
    eotf: DisplayIdEotf | None = None
    enumerated_timings: list[DisplayIdEnumeratedTiming] = field(default_factory=list)
    parse_warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Top-level EDID model
# ---------------------------------------------------------------------------

@dataclass
class EdidData:
    """Complete parsed EDID structure."""
    raw: bytes
    base: BaseBlock
    cta: CtaBlock | None = None
    displayid: DisplayIdBlock | None = None
    extra_blocks: list[bytes] = field(default_factory=list)
    parse_warnings: list[str] = field(default_factory=list)
