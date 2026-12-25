"""Data classes for parsed EDID structures."""

from __future__ import annotations

from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Base block models
# ---------------------------------------------------------------------------

@dataclass
class DetailedTiming:
    """Wire counts for one EDID timing. Vertical counts are per field."""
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
    h_sync_positive: bool | None
    v_sync_positive: bool | None
    interlaced: bool
    h_border: int = 0
    v_border: int = 0
    sync_type: int = 3
    stereo_mode: int = 0
    serrated: bool | None = None
    sync_on_green: bool | None = None

    @property
    def h_total(self) -> int:
        return self.h_active + self.h_blanking

    @property
    def frame_v_active(self) -> int:
        return self.v_active * (2 if self.interlaced else 1)

    @property
    def frame_v_blanking(self) -> int:
        return self.v_blanking * 2 + 1 if self.interlaced else self.v_blanking

    @property
    def frame_v_total(self) -> int:
        return self.frame_v_active + self.frame_v_blanking

    @property
    def frame_v_front_porch(self) -> int:
        return self.v_front_porch * (2 if self.interlaced else 1)

    @property
    def frame_v_sync_width(self) -> int:
        return self.v_sync_width * (2 if self.interlaced else 1)

    @property
    def frame_rate(self) -> float:
        total = self.h_total * self.frame_v_total
        return self.pixel_clock_khz * 1000 / total if total else 0.0

    @property
    def refresh_rate(self) -> float:
        return self.frame_rate * (2 if self.interlaced else 1)

    @property
    def h_rate_khz(self) -> float:
        return self.pixel_clock_khz / self.h_total if self.h_total else 0.0


@dataclass
class DisplayRangeLimits:
    """EDID Display Range Limits Descriptor."""
    min_v_rate_hz: int
    max_v_rate_hz: int
    min_h_rate_khz: int
    max_h_rate_khz: int
    max_pixel_clock_mhz: float
    timing_support: int = 0
    formula_data: bytes = b""


@dataclass
class DisplayDescriptor:
    """Generic EDID Display Descriptor."""
    tag: int
    raw: bytes
    # DCM 1.0 §3. Red, green and blue (a3, a2) pairs, in signed hundredths.
    dcm_coefficients: tuple[tuple[int, int], ...] | None = None

    @property
    def text(self) -> str | None:
        if self.tag not in (0xFC, 0xFE, 0xFF):
            return None
        return self.raw[5:18].split(b"\n", 1)[0].decode("ascii", errors="replace").rstrip(" \0")


@dataclass
class VideoInputDefinition:
    """EDID video input definition (byte 20)."""
    is_digital: bool
    bit_depth: int | None
    interface: str | None
    dfp_compatible: bool | None = None
    analog_level: int | None = None
    blank_to_black_setup: bool | None = None
    separate_sync: bool | None = None
    composite_sync: bool | None = None
    sync_on_green: bool | None = None
    serration: bool | None = None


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
    manufacture_week: int | None
    manufacture_year: int | None
    model_year: int | None = None
    aspect_ratio: float | None = None
    default_gtf: bool = False
    preferred_timing_present: bool = False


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
    descriptors: list[DetailedTiming | DisplayDescriptor] = field(default_factory=list)
    additional_standard_timings: list[StandardTiming] = field(default_factory=list)
    established_timings_iii: list[int] = field(default_factory=list)
    cvt_timings: list[CvtTiming] = field(default_factory=list)
    parse_warnings: list[str] = field(default_factory=list)


@dataclass
class StandardTiming:
    """EDID Standard Timing entry (2 bytes each, 8 entries in base block)."""
    h_active: int  # horizontal active pixels
    aspect_ratio: str  # "1:1" replaces "16:10" before EDID 1.3
    refresh_rate: int  # vertical frequency in Hz
    # Byte position is inspection metadata. Keep the three public positional fields.
    offset: int | None = field(default=None, compare=False, repr=False, kw_only=True)

    @property
    def v_active(self) -> int:
        a, b = map(int, self.aspect_ratio.split(":"))
        return self.h_active * b // a


@dataclass
class CvtTiming:
    """Three-byte CVT declaration. Reduced blanking always means 60 Hz."""

    v_active: int
    aspect_ratio: str
    preferred_rate: int
    rates: list[int]
    reduced_blanking: bool
    # An unsupported VTB preference remains on the wire even when the
    # effective rate above is the Table 2-7 fallback.
    unsupported_preference: int | None = None

    @property
    def h_active(self) -> int:
        a, b = map(int, self.aspect_ratio.split(":"))
        return self.v_active * a // (8 * b) * 8


@dataclass(frozen=True, slots=True)
class DpvlBlock:
    """DPVL-EXT 1.0. Native panel size, packet transport and frame buffer are independent.

    The maximum transmission rate is in millions of 24-bit words per second.
    Porches are vertical front, sync, back (lines), then horizontal front, sync,
    back (pixels). A delay of None exceeds 1.6 seconds. VESA recommends USB polling.
    A packet_mask of None preserves an unresolved low-byte placement at 17h.
    """

    raw: bytes
    version: int
    protocol_version: int
    level: int
    native_width: int
    native_height: int
    min_refresh_hz: int | None
    max_refresh_hz: int | None
    transmission_rate: int
    porches: tuple[int, int, int, int, int, int]
    control_mask: int
    buffer_width: int
    buffer_height: int
    color_formats: int
    rgb_bits: tuple[int, int, int]
    mono_bits: int
    packet_mask: int | None
    scaling_flags: int
    max_expansion: int
    max_shrinkage: int
    max_input_width: int | None
    max_output_width: int | None
    transparency_bits: int
    gamma_bits: tuple[int, int, int]
    misc_flags: int
    delay_indices: tuple[int, ...]
    delays_ps: tuple[int | None, ...]


@dataclass(frozen=True, slots=True)
class DisplayInfoCurve:
    """DI-EXT luminance samples in input order, including the implicit 255 endpoint."""

    channel: str
    samples: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class DisplayInfoBlock:
    """VESA Display Information, release A. Clocks are per link and depths are in wire order."""

    raw: bytes
    version: int
    interface_code: int
    interface: str
    interface_version: str | None
    data_enable_high: bool | None
    shift_clock: str
    hdcp: bool
    double_clocking: bool
    packetized_video: bool
    data_format_code: int
    data_format: str
    min_clock_mhz: int | None
    max_clock_mhz: int | None
    crossover_mhz: int | None
    subpixel_layout: str
    subpixel_configuration: str
    subpixel_shape: str
    horizontal_pitch_mm: float | None
    vertical_pitch_mm: float | None
    fixed_pixel_format: bool
    view_direction: str
    transparent_background: bool
    physical_implementation: str
    ddc_ci: bool
    legacy_modes: bool
    stereo_video: str
    scaler: bool
    image_centering: bool
    conditional_update: bool
    interlaced: bool
    frame_lock: bool
    conversion: str
    vertical_conversion_hz: float | None
    horizontal_conversion_khz: float | None
    orientation_type: str
    orientation: str | None
    zero_pixel: str | None
    scan_direction: str | None
    standalone_projector: bool | None
    default_color: str
    preferred_color: str
    supported_colors: tuple[str, ...]
    dithering: bool
    bgr_depths: tuple[int | None, ...]
    component_depths: tuple[int | None, ...]
    aspect_modes: tuple[str, ...]
    curves: tuple[DisplayInfoCurve, ...]
    parse_warnings: tuple[str, ...]


@dataclass
class VtbBlock:
    """VESA Video Timing Block extension, with each list in on-wire order."""

    raw: bytes
    detailed_timings: list[DetailedTiming]
    cvt_timings: list[CvtTiming]
    standard_timings: list[StandardTiming]


@dataclass(frozen=True)
class LocalizedTable:
    """One LS-EXT locale, with its byte span in the physical extension."""

    offset: int
    size: int
    encoding: str
    language: str
    country: int
    manufacturer: str
    model: str
    serial: str


@dataclass(frozen=True)
class LocalizedBlock:
    """VESA LS-EXT identity strings in priority order."""

    raw: bytes
    version: int
    revision: int
    unicode_version: str
    tables: tuple[LocalizedTable, ...]
    parse_warnings: tuple[str, ...] = ()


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
    max_channels: int | None  # absent for opaque formats, levels and reserved zeros
    sample_rates_khz: list[float]
    raw: bytes  # full 3-byte SAD for format-dependent data
    max_bitrate_kbps: int | None = None  # compressed formats 2 through 8
    bit_depths: list[int] = field(default_factory=list)
    profile: int | None = None
    format_code_extension: int | None = None
    format_flags: int | None = None
    level: int | None = None
    record_index: int | None = None
    index: int | None = None
    codec_flags: dict[str, bool] = field(default_factory=dict)
    cru_channels: int | None = None  # CRU’s generic editor value, never a decoded codec limit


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
    flw_frw: bool = False
    tpfl_tpfr: bool = False
    tpc: bool = False
    tpfc: bool = False
    ls_rs: bool = False
    lfe2: bool = False
    tpbc: bool = False
    sil_sir: bool = False
    tpsil_tpsir: bool = False
    tpbl_tpbr: bool = False
    btfc: bool = False
    btfl_btfr: bool = False
    tpls_tprs: bool = False


@dataclass
class VideoCapability:
    """CTA-861 Video Capability Data Block."""
    selectable_ycc_quantization: bool  # QY bit 7
    selectable_rgb_quantization: bool  # QS bit 6
    raw_byte: int
    # Zero means unsupported for CE/IT and inherit CE or IT for PT.
    # 1=always overscanned, 2=always underscanned, 3=supports both.
    ce_overunderscan: int = 0
    it_overunderscan: int = 0
    pt_overunderscan: int = 0


@dataclass
class Y420CapabilityMap:
    """CTA-861 YCbCr 4:2:0 Capability Map Data Block."""
    svd_indices: list[int]  # zero-based regular SVDs in EDID order
    raw_payload: bytes
    all_modes: bool = False


@dataclass
class RoomConfiguration:
    """CTA room geometry. Location coordinates are fractions of the three maxima."""

    speaker_mask: int
    speaker_count: int | None
    has_locations: bool
    maximum_dm: tuple[int, int, int] | None
    display_position: tuple[float, float, float] | None


@dataclass
class SpeakerLocation:
    channel: int
    speaker_id: int
    active: bool
    position: tuple[float, float, float] | None


@dataclass
class HdmiAudioDescriptor:
    format_code: int
    max_channels: int
    sample_rates_khz: list[float]
    format_flags: int
    bit_depths: list[int]


@dataclass
class HdmiAudio:
    max_streams: int
    non_mixed: bool
    descriptors: list[HdmiAudioDescriptor]
    speaker_mask: int | None
    layout: int | None


@dataclass
class HdmiVsdb:
    """HDMI vendor record. Offsets include its three-byte OUI."""

    raw_payload: bytes
    max_tmds_clock_mhz: int
    source_physical_address: str
    dc_30bit: bool
    dc_36bit: bool
    dc_48bit: bool
    dc_y444: bool
    content_type_graphics: bool = False
    content_type_photo: bool = False
    content_type_cinema: bool = False
    content_type_game: bool = False
    video_latency_ms: int | None = None
    audio_latency_ms: int | None = None
    interlaced_video_latency_ms: int | None = None
    interlaced_audio_latency_ms: int | None = None
    supports_ai: bool = False
    dual_link_dvi: bool = False
    latency_present: bool = False
    interlaced_latency_present: bool = False
    video_supported: bool | None = None
    audio_supported: bool | None = None
    interlaced_video_supported: bool | None = None
    interlaced_audio_supported: bool | None = None
    video_present: bool = False
    image_size_code: int = 0
    hdmi_vics: list[int] = field(default_factory=list)
    three_d_present: bool = False
    three_d_multi: int = 0
    three_d_structures_all: int = 0
    three_d_mask: int | None = None
    issues: list[str] = field(default_factory=list)
    three_d_entries: list[tuple[int, int, int]] = field(default_factory=list)


@dataclass
class AmdVsdb:
    """AMD FreeSync range and explicitly advertised support."""

    raw_payload: bytes
    version: int
    min_refresh_rate_hz: int
    max_refresh_rate_hz: int
    freesync_supported: bool = False
    feature_caps: int = 0
    freesync_vcp_code: int = 0
    legacy_max_refresh_rate_hz: int = 0
    replay_supported: bool = False
    panel_type: int | None = None
    luminance_codes: list[int] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


@dataclass
class DolbyVisionVsdb:
    """Unknown Dolby Vision versions and layouts retain their original bytes."""

    raw_payload: bytes
    version: int
    profile: DolbyVisionProfile | None = None
    issues: list[str] = field(default_factory=list)


@dataclass
class DolbyVisionProfile:
    """Version-specific Dolby Vision details. Coordinates are normalized x and y."""

    version: int
    supports_global_dimming: bool
    dm_version: int
    backlight_min: int | None = None
    backlight_max: int | None = None
    target_min_pq: int | None = None
    target_max_pq: int | None = None
    red_x: float = 0
    red_y: float = 0
    green_x: float = 0
    green_y: float = 0
    blue_x: float = 0
    blue_y: float = 0
    white_x: float | None = None
    white_y: float | None = None
    dm_minor_version: int | None = None
    target_min_nits: float | None = None
    target_max_nits: float | None = None
    supports_yuv422_12bit: bool = False
    supports_2160p60: bool | None = None
    supports_backlight_control: bool | None = None
    low_latency: bool | None = None
    interface: int | None = None
    p3_d65: bool | None = None
    rgb_444_depth: int | None = None


@dataclass
class HfVsdb:
    """Forum VSDB or SCDB. Physical limits and raw selectors are kept separate."""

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
    dsc_frl_rate: int = 0
    dsc_max_slices_code: int | None = None
    dsc_max_chunk_code: int | None = None
    dsc_clock_per_slice_mhz: int = 0
    dsc_max_chunk_kib: int | None = None
    vrr_min_present: bool = False
    vrr_max_present: bool = False
    is_scdb: bool = False
    rr_capable: bool = False
    cable_status: bool = False
    color_content_bpc: bool = False
    scramble_low_rates: bool = False
    independent_view: bool = False
    dual_view: bool = False
    osd_disparity: bool = False
    uhd_vic: bool = False
    dc_420_30bit: bool = False
    dc_420_36bit: bool = False
    dc_420_48bit: bool = False
    fapa_end_extended: bool = False
    qms: bool = False
    m_delta: bool = False
    cinema_vrr: bool = False
    negative_mvrr: bool = False
    fva: bool = False
    dsc_native_420: bool = False
    qms_tfr_max: bool = False
    qms_tfr_min: bool = False
    dsc_all_bpp: bool = False
    dsc_16bpc: bool = False
    dsc_12bpc: bool = False
    dsc_10bpc: bool = False
    issues: list[str] = field(default_factory=list)


@dataclass
class ShortVideoDescriptor:
    """CTA-861 Short Video Descriptor."""
    vic: int
    native: bool
    y420_capable: bool = False
    record_index: int | None = None
    index: int | None = None
    svd_index: int | None = None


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
    max_luminance_cd_m2: float | None = None
    max_frame_avg_luminance_cd_m2: float | None = None
    min_luminance_cd_m2: float | None = None


@dataclass
class ColorimetryData:
    """CTA-861 Colorimetry Data Block."""
    bt2020_rgb: bool
    bt2020_ycc: bool
    dci_p3: bool
    raw_payload: bytes
    xvycc601: bool = False
    xvycc709: bool = False
    sycc601: bool = False
    opycc601: bool = False
    oprgb: bool = False
    bt2020_cycc: bool = False
    ictcp: bool = False
    srgb: bool = False
    default_rgb: bool = False
    metadata_profiles: int = 0


@dataclass
class HdrDynamicMetadata:
    """CTA-861 HDR Dynamic Metadata Data Block (extended tag 0x07)."""
    supported_types: list[int]  # list of supported HDR dynamic metadata type codes
    raw_payload: bytes
    entries: list[tuple[int, bytes]] = field(default_factory=list)


@dataclass
class Hdr10Plus:
    """HDR10+ vendor video data. Luminance fields are indices, not cd/m²."""

    application_version: int
    full_frame_peak_luminance_index: int
    peak_luminance_index: int
    extra: bytes = b""


@dataclass
class DolbyAudio:
    """Dolby vendor audio flags, separate from the video and audio format descriptors."""

    version: int
    headphone_only: bool
    height_zone: bool
    surround_zone: bool
    center_zone: bool
    mat_pcm_48_only: bool
    extra: bytes = b""


@dataclass
class InfoFrameBlock:
    """CTA-861-I §7.5.9, in priority order. Only vendor entries carry an IEEE OUI."""

    additional_vsifs: int
    descriptors: list[tuple[int, int | None, bytes]]
    processing_data: bytes = b""


@dataclass
class DisplayTransfer:
    """VESA DTCDB. Absolute 10-bit samples include the implied white endpoint."""

    channel: int
    points: list[int]


@dataclass
class DisplayDevice:
    """VESA DDDB v1 (CTA extended tag 2). Native format fields are exact stored words."""

    interface_type: int
    interface_value: int
    interface_version: int
    interface_release: int
    content_protection: int
    min_clock_mhz: int
    max_clock_mhz: int
    native_width_code: int
    native_height_code: int
    aspect_ratio: float
    orientation: int
    rotation: int
    zero_pixel: int
    scan_direction: int
    subpixel_layout: int
    horizontal_pitch_mm: float
    vertical_pitch_mm: float
    dithering: int
    direct_drive: bool
    overdrive_not_recommended: bool
    deinterlacing: bool
    audio_supported: bool
    separate_audio_inputs: bool
    audio_input_override: bool
    audio_delay_ms: int | None
    frame_rate_conversion: int
    frame_rate_range_hz: int
    nominal_rate_hz: int
    interface_bit_depth: int
    display_bit_depth: int
    additional_primaries: list[tuple[float, float]]
    white_to_black: bool
    response_time_ms: int
    overscan_horizontal_percent: int
    overscan_vertical_percent: int


@dataclass
class NativeVideoResolution:
    reference: int
    width_mm: float | None = None
    height_mm: float | None = None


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


@dataclass(frozen=True)
class ProductInformation:
    """CTA-861.7 §7.5.20. Keep unrecognized versions distinct from Version 0."""

    identifier: str | None
    version: int | None = None
    name: str | None = None
    issue: str | None = None


@dataclass
class CtaRecord:
    """A single physical data block, retained even on an unknown or malformed payload."""

    offset: int
    tag: int
    payload: bytes
    decoded: object | None = None
    error: str | None = None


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
    records: list[CtaRecord] = field(default_factory=list)
    underscan: bool = False
    basic_audio: bool = False
    ycbcr444: bool = False
    ycbcr422: bool = False
    native_dtds: int = 0
    y420_video_data_block: list[ShortVideoDescriptor] = field(default_factory=list)
    video_preferences: list[int] = field(default_factory=list)
    native_video_resolution: NativeVideoResolution | None = None
    displayid_timings: list[DisplayIdTiming] = field(default_factory=list)
    displayid_enumerated_timings: list[DisplayIdEnumeratedTiming] = field(default_factory=list)
    hdmi_audio: HdmiAudio | None = None
    room_configuration: RoomConfiguration | None = None
    speaker_locations: list[SpeakerLocation] = field(default_factory=list)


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
    timing_type: int = 1
    aspect_code: int = 8
    stereo: int = 0
    ycbcr420: bool = False
    dsc_passthrough: bool = False
    revision: int = 0
    record_index: int = 0
    slot: int = 0
    offset: int = 0
    extra: bytes = b""

    @property
    def frame_rate(self) -> float:
        return self.pixel_clock_khz * 1000 / ((self.h_active + self.h_blank) * (self.v_active + self.v_blank))

    @property
    def refresh_rate(self) -> float:
        """Vertical frequency in fields per second, including interlaced signals."""
        return self.frame_rate * (2 if self.interlaced else 1)


@dataclass
class DisplayIdDataBlock:
    """Unmodified record, retaining all flag bits and its physical extension offset."""
    tag: int
    revision: int
    payload: bytes
    offset: int = 0

    @property
    def version(self) -> int:
        return self.revision & 7


@dataclass
class DisplayIdProductIdentity:
    """The manufacturer is three ASCII letters in 1.x and a three-octet OUI in 2.x."""
    manufacturer: str
    product_code: int
    serial_number: int
    model_year: int | None
    model_string: str
    week: int = 0

    @property
    def is_model_year(self) -> bool:
        return self.week == 255


@dataclass
class DisplayIdDisplayParams:
    """DisplayID sizes in micrometres and encoded native format, without EDID DTD biases."""
    h_image_size_um: int
    v_image_size_um: int
    h_pixel_count: int
    v_pixel_count: int
    feature_bits: int
    gamma: float | None
    aspect_ratio: float | None
    color_depth: int | None
    native_color_depth: int | None = None
    chromaticity: tuple[float, ...] = ()
    max_luminance: float | None = None
    peak_luminance: float | None = None
    min_luminance: float | None = None
    technology: int | None = None
    dark_theme: bool | None = None
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class DisplayIdBrightnessRange:
    """SDR brightness limits in cd/m². Each negative-zero field is independently unspecified."""

    min_sdr_luminance: float | None
    max_suggested_sdr_luminance: float | None
    max_boost_sdr_luminance: float | None
    record_index: int


@dataclass(frozen=True)
class DisplayIdDisplayPort:
    """VESA organization block (DisplayID 2.1a Table B-1), independent of live DPCD state."""

    interface: str
    default_rgb: str
    streams: int
    overlap_pixels: int
    dsc_target_bpp: float | None


@dataclass
class DisplayIdInterfaceFeatures:
    """Available depths are sets. Singular values are the highest specified depths."""
    interface_type: str | None
    audio_support: bool | None
    color_depth_rgb: int | None
    color_depth_ycbcr444: int | None
    color_depth_ycbcr422: int | None
    raw_payload: bytes
    rgb: tuple[int, ...] = ()
    ycbcr444: tuple[int, ...] = ()
    ycbcr422: tuple[int, ...] = ()
    ycbcr420: tuple[int, ...] = ()
    links: int | None = None
    interface_version: str | None = None
    minimum_420_khz: int | None = None
    audio_flags: int | None = None
    color_combinations: tuple[int, ...] = ()
    record_index: int = 0
    interface_code: int | None = None
    protection: int | None = None
    protection_version: str | None = None
    spread: int | None = None
    spread_percent: float | None = None
    lvds_flags: int | None = None
    signal_flags: int | None = None
    color_eotf_flags: int | None = None
    audio_rates_khz: tuple[float, ...] = ()


@dataclass
class DisplayIdEotf:
    """Transfer Characteristics, tag 0x0E."""
    eotf_count: int
    raw_payload: bytes
    curves: tuple[bytes, ...] = ()
    transfer_id: int = 0
    record_index: int = 0

    @property
    def has_transfer_data(self) -> bool:
        """Does a declared curve carry data beyond the implicit white endpoint?"""
        if not self.raw_payload or not self.curves:
            return False
        # DisplayID 1.3 §4.11, Table 4-46. Bit 7 identifies a white curve first.
        # Bit 6 identifies individual responses, following white if present.
        control = self.raw_payload[0]
        if control & 0x40:
            return any(self.curves)
        return bool(control & 0x80 and self.curves[0])


@dataclass
class DisplayIdEnumeratedTiming:
    """Additional detailed, formula-based, standard or nested CTA timing."""
    timing_type: str
    h_active: int
    v_active: int
    refresh_rate: float
    description: str
    code: int | None = None
    pixel_clock_khz: int = 0
    interlaced: bool = False
    preferred: bool = False
    record_index: int = 0
    slot: int = 0
    offset: int = 0
    nominal_hz: float | None = None
    h_total: int = 0
    v_total: int = 0
    sync: tuple[int, ...] = ()
    ycbcr420: bool = False
    alternate_rate: bool = False
    stereo: int = 0
    h_image_size_mm: int | None = None
    v_image_size_mm: int | None = None
    method: str | None = None
    h_blank: int | None = None
    min_vblank_us: int | None = None
    early_vsync: bool | None = None
    aspect_code: int | None = None
    aspect_ratio: float | None = None
    v_blank: int | None = None


@dataclass
class DisplayIdTiledTopology:
    """Grid counts and pixel dimensions are sizes. Tile coordinates start at zero."""
    columns: int
    rows: int
    column: int
    row: int
    tile_width: int
    tile_height: int
    manufacturer: str
    product_code: int
    serial_number: int
    single_enclosure: bool
    single_tile_behavior: int
    partial_tile_behavior: int
    pixel_multiplier: int
    top_bezel: int
    bottom_bezel: int
    right_bezel: int
    left_bezel: int


@dataclass
class DisplayIdRange:
    min_clock_khz: int
    max_clock_khz: int
    min_hz: int
    max_hz: int
    min_h_khz: int | None = None
    max_h_khz: int | None = None
    min_h_blank: int | None = None
    min_v_blank: int | None = None
    flags: int = 0
    record_index: int = 0
    interlaced: bool | None = None
    cvt: bool | None = None
    cvt_rb: bool | None = None
    discrete: bool | None = None
    seamless: bool | None = None


@dataclass
class DisplayIdAdaptiveSync:
    min_hz: int
    max_hz: int
    native: bool
    seamless: bool
    adaptive_vtotal: bool
    increase_ms: float
    decrease_ms: float
    increase_no_jitter: bool = False
    decrease_no_jitter: bool = False
    record_index: int = 0
    slot: int = 0
    offset: int = 0
    extra: bytes = b""


@dataclass
class DisplayIdCodeList:
    family: str
    codes: list[int]
    bitmap: bool
    record_index: int
    wide: bool = False


@dataclass
class DisplayIdCtaRecord:
    """A CTA record in a DisplayID 0x81 collection. Offset is relative to the extension."""
    record_index: int
    offset: int
    tag: int
    payload: bytes
    decoded: object | None = None
    error: str | None = None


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
    tiled_topology: DisplayIdTiledTopology | None = None
    code_lists: list[DisplayIdCodeList] = field(default_factory=list)
    timing_ranges: list[DisplayIdRange] = field(default_factory=list)
    adaptive_sync: list[DisplayIdAdaptiveSync] = field(default_factory=list)
    nested_cta_records: list[DisplayIdCtaRecord] = field(default_factory=list)
    interfaces: list[DisplayIdInterfaceFeatures] = field(default_factory=list)
    displayport: list[DisplayIdDisplayPort] = field(default_factory=list)
    brightness_ranges: list[DisplayIdBrightnessRange] = field(default_factory=list)
    eotfs: list[DisplayIdEotf] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Top-level EDID model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Extension:
    """An extension in physical order, including opaque and damaged blocks."""

    index: int
    raw: bytes
    decoded: CtaBlock | DisplayIdBlock | DisplayInfoBlock | VtbBlock | LocalizedBlock | DpvlBlock | None = None
    error: str | None = None

    @property
    def tag(self) -> int:
        return self.raw[0]


@dataclass
class EdidData:
    """Complete EDID. Singular properties select one physical extension."""

    raw: bytes
    base: BaseBlock
    cta: CtaBlock | None = None
    displayid: DisplayIdBlock | None = None
    extra_blocks: list[bytes] = field(default_factory=list)
    parse_warnings: list[str] = field(default_factory=list)
    extensions: tuple[Extension, ...] = ()
    cta_index: int | None = None
    displayid_index: int | None = None
    cta_collection_index: int | None = None

    @property
    def product_information(self) -> ProductInformation | None:
        """Use the first physical PIDB, including one embedded in DisplayID."""
        for ext in self.extensions:
            data = ext.decoded
            rows: list[CtaRecord] | list[DisplayIdCtaRecord]
            if isinstance(data, CtaBlock):
                rows = data.records
            elif isinstance(data, DisplayIdBlock):
                rows = data.nested_cta_records
            else:
                continue
            for row in rows:
                if row.tag == 7 and row.payload[:1] == b"\x21":
                    return row.decoded if isinstance(row.decoded, ProductInformation) else None
        return None

    @property
    def display_name(self) -> str | None:
        """Prefer a CTA product name. Leave the editable base descriptor intact."""
        product = self.product_information
        if product and product.name:
            # Seven-bit ASCII includes terminal controls. Escape them in display labels.
            return "".join(c if c.isprintable() else f"\\x{ord(c):02x}" for c in product.name)
        return self.base.monitor_name

    @property
    def effective_extension_count(self) -> int:
        from ..layout import extension_count

        return extension_count(self.raw)

    def extension(self, index: int) -> Extension:
        if type(index) is not int or not 1 <= index <= len(self.extensions):
            raise ValueError(f"Extension index out of range: {index}")
        return self.extensions[index - 1]

    def with_extension(self, index: int) -> EdidData:
        """Bind ordinary field edits to a particular CTA or DisplayID section."""
        from dataclasses import replace

        ext = self.extension(index)
        if ext.error:
            raise ValueError(f"Extension {index}: {ext.error}")
        if isinstance(ext.decoded, CtaBlock):
            return replace(self, cta=ext.decoded, cta_index=index, cta_collection_index=None)
        if isinstance(ext.decoded, DisplayIdBlock):
            return replace(self, displayid=ext.decoded, displayid_index=index, cta_collection_index=None)
        raise ValueError(f"Extension {index} is not an editable CTA or DisplayID section")

    def with_cta_collection(self, index: int, record: int) -> EdidData:
        """Select a CTA collection (DisplayID data block 0x81) by its physical location."""
        from dataclasses import replace

        ext = self.extension(index)
        if ext.error or not isinstance(ext.decoded, DisplayIdBlock):
            raise ValueError(f"Extension {index} must be a readable DisplayID section")
        rows = ext.decoded.data_blocks
        if type(record) is not int or not 0 <= record < len(rows) or rows[record].tag != 0x81:
            raise ValueError(f"Record {record} is not a CTA collection in DisplayID extension {index}")
        return replace(
            self, displayid=ext.decoded, displayid_index=index, cta_collection_index=record,
            cta=None, cta_index=None,
        )
