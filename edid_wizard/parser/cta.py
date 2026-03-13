"""CTA-861 extension block parser (HF-VSDB, HDMI VSDB, other data blocks)."""

from __future__ import annotations

from ._common import BLOCK_SIZE, OUI_HDMI, OUI_HF_VSDB, TAG_VSDB, validate_checksum
from .base import _parse_detailed_timing
from .models import (
    AmdVsdb,
    ColorimetryData,
    Cta3dStructure,
    CtaBlock,
    DetailedTiming,
    DolbyVisionProfile,
    DolbyVisionVsdb,
    HdmiVsdb,
    HdrDynamicMetadata,
    HdrStaticMetadata,
    HfVsdb,
    ShortAudioDescriptor,
    ShortVideoDescriptor,
    SpeakerAllocation,
    VicResolution,
    VideoCapability,
    Y420CapabilityMap,
)

# CTA-861 data block tags
TAG_AUDIO = 1       # Audio Data Block
TAG_VIDEO = 2       # Video Data Block
TAG_SPEAKER = 4     # Speaker Allocation Data Block
TAG_EXTENDED = 7    # Use Extended Tag Code

# Extended tag codes
EXT_TAG_VIDEO_CAPABILITY = 0x00
EXT_TAG_VSVDB = 0x01  # Vendor-Specific Video Data Block
EXT_TAG_COLORIMETRY = 0x05
EXT_TAG_HDR_STATIC = 0x06
EXT_TAG_HDR_DYNAMIC = 0x07
EXT_TAG_Y420_CAP_MAP = 0x0F

# OUIs for known VSDBs (stored LSB-first)
OUI_AMD = bytes([0x1A, 0x00, 0x00])       # AMD FreeSync: registered 00-00-1A
OUI_DOLBY = bytes([0x46, 0xD0, 0x00])     # Dolby Vision: registered 00-D0-46

# Sample rate values corresponding to bits 0-6 of SAD byte 1
_SAMPLE_RATES_KHZ = [32, 44, 48, 88, 96, 176, 192]

# ---------------------------------------------------------------------------
# VIC-to-resolution lookup table
# Maps VIC code -> (width, height, refresh_hz, interlaced)
# ---------------------------------------------------------------------------
_VIC_TABLE: dict[int, tuple[int, int, float, bool]] = {
    1: (640, 480, 60.0, False),
    2: (720, 480, 60.0, False),       # 4:3
    3: (720, 480, 60.0, False),       # 16:9
    4: (1280, 720, 60.0, False),
    5: (1920, 1080, 60.0, True),
    6: (1440, 480, 60.0, True),       # 4:3
    7: (1440, 480, 60.0, True),       # 16:9
    8: (720, 240, 60.0, False),       # 4:3 (240p)
    9: (720, 240, 60.0, False),       # 16:9 (240p)
    10: (2880, 480, 60.0, True),      # 4:3
    11: (2880, 480, 60.0, True),      # 16:9
    12: (2880, 240, 60.0, False),     # 4:3
    13: (2880, 240, 60.0, False),     # 16:9
    14: (1440, 480, 60.0, False),     # 4:3
    15: (1440, 480, 60.0, False),     # 16:9
    16: (1920, 1080, 60.0, False),
    17: (720, 576, 50.0, False),      # 4:3
    18: (720, 576, 50.0, False),      # 16:9
    19: (1280, 720, 50.0, False),
    20: (1920, 1080, 50.0, True),
    21: (1440, 576, 50.0, True),      # 4:3
    22: (1440, 576, 50.0, True),      # 16:9
    23: (720, 288, 50.0, False),      # 4:3
    24: (720, 288, 50.0, False),      # 16:9
    25: (2880, 576, 50.0, True),      # 4:3
    26: (2880, 576, 50.0, True),      # 16:9
    27: (2880, 288, 50.0, False),     # 4:3
    28: (2880, 288, 50.0, False),     # 16:9
    29: (1440, 576, 50.0, False),     # 4:3
    30: (1440, 576, 50.0, False),     # 16:9
    31: (1920, 1080, 50.0, False),
    32: (1920, 1080, 24.0, False),
    33: (1920, 1080, 25.0, False),
    34: (1920, 1080, 30.0, False),
    35: (2880, 480, 60.0, False),     # 4:3
    36: (2880, 480, 60.0, False),     # 16:9
    37: (2880, 576, 50.0, False),     # 4:3
    38: (2880, 576, 50.0, False),     # 16:9
    39: (1920, 1080, 50.0, True),     # 1250 total
    40: (1920, 1080, 100.0, True),
    41: (1280, 720, 100.0, False),
    42: (720, 576, 100.0, False),     # 4:3
    43: (720, 576, 100.0, False),     # 16:9
    44: (1440, 576, 100.0, True),     # 4:3
    45: (1440, 576, 100.0, True),     # 16:9
    46: (1920, 1080, 120.0, True),
    47: (1280, 720, 120.0, False),
    48: (720, 480, 120.0, False),     # 4:3
    49: (720, 480, 120.0, False),     # 16:9
    50: (1440, 480, 120.0, True),     # 4:3
    51: (1440, 480, 120.0, True),     # 16:9
    52: (720, 576, 200.0, False),     # 4:3
    53: (720, 576, 200.0, False),     # 16:9
    54: (1440, 576, 200.0, True),     # 4:3
    55: (1440, 576, 200.0, True),     # 16:9
    56: (720, 480, 240.0, False),     # 4:3
    57: (720, 480, 240.0, False),     # 16:9
    58: (1440, 480, 240.0, True),     # 4:3
    59: (1440, 480, 240.0, True),     # 16:9
    60: (1280, 720, 24.0, False),
    61: (1280, 720, 25.0, False),
    62: (1280, 720, 30.0, False),
    63: (1920, 1080, 120.0, False),
    64: (1920, 1080, 100.0, False),
    65: (1280, 720, 24.0, False),     # 64:27
    66: (1280, 720, 25.0, False),     # 64:27
    67: (1280, 720, 30.0, False),     # 64:27
    68: (1280, 720, 50.0, False),     # 64:27
    69: (1280, 720, 60.0, False),     # 64:27
    70: (1280, 720, 100.0, False),    # 64:27
    71: (1280, 720, 120.0, False),    # 64:27
    72: (1920, 1080, 24.0, False),    # 64:27
    73: (1920, 1080, 25.0, False),    # 64:27
    74: (1920, 1080, 30.0, False),    # 64:27
    75: (1920, 1080, 50.0, False),    # 64:27
    76: (1920, 1080, 60.0, False),    # 64:27
    77: (1920, 1080, 100.0, False),   # 64:27
    78: (1920, 1080, 120.0, False),   # 64:27
    79: (1680, 720, 24.0, False),     # 64:27
    80: (1680, 720, 25.0, False),     # 64:27
    81: (1680, 720, 30.0, False),     # 64:27
    82: (1680, 720, 50.0, False),     # 64:27
    83: (1680, 720, 60.0, False),     # 64:27
    84: (1680, 720, 100.0, False),    # 64:27
    85: (1680, 720, 120.0, False),    # 64:27
    86: (2560, 1080, 24.0, False),    # 64:27
    87: (2560, 1080, 25.0, False),    # 64:27
    88: (2560, 1080, 30.0, False),    # 64:27
    89: (2560, 1080, 50.0, False),    # 64:27
    90: (2560, 1080, 60.0, False),    # 64:27
    91: (2560, 1080, 100.0, False),   # 64:27
    92: (2560, 1080, 120.0, False),   # 64:27
    93: (3840, 2160, 24.0, False),
    94: (3840, 2160, 25.0, False),
    95: (3840, 2160, 30.0, False),
    96: (3840, 2160, 50.0, False),
    97: (3840, 2160, 60.0, False),
    98: (4096, 2160, 24.0, False),
    99: (4096, 2160, 25.0, False),
    100: (4096, 2160, 30.0, False),
    101: (4096, 2160, 50.0, False),
    102: (4096, 2160, 60.0, False),
    103: (3840, 2160, 24.0, False),   # 64:27
    104: (3840, 2160, 25.0, False),   # 64:27
    105: (3840, 2160, 30.0, False),   # 64:27
    106: (3840, 2160, 50.0, False),   # 64:27
    107: (3840, 2160, 120.0, False),  # 64:27
    108: (1280, 720, 48.0, False),
    109: (1280, 720, 48.0, False),    # 64:27
    110: (1680, 720, 48.0, False),    # 64:27
    111: (1920, 1080, 48.0, False),
    112: (1920, 1080, 48.0, False),   # 64:27
    113: (2560, 1080, 48.0, False),   # 64:27
    114: (3840, 2160, 48.0, False),
    115: (4096, 2160, 48.0, False),
    116: (3840, 2160, 48.0, False),   # 64:27
    117: (3840, 2160, 100.0, False),
    118: (3840, 2160, 100.0, False),  # 64:27 (also in some refs)
    119: (3840, 2160, 120.0, False),
    120: (3840, 2160, 100.0, False),  # 64:27
    121: (5120, 2160, 24.0, False),   # 64:27
    122: (5120, 2160, 25.0, False),   # 64:27
    123: (5120, 2160, 30.0, False),   # 64:27
    124: (5120, 2160, 48.0, False),   # 64:27
    125: (5120, 2160, 50.0, False),   # 64:27
    126: (5120, 2160, 60.0, False),   # 64:27
    127: (5120, 2160, 100.0, False),  # 64:27
    # VICs 193-219: 8K modes (CTA-861-H)
    193: (7680, 4320, 24.0, False),
    194: (7680, 4320, 25.0, False),
    195: (7680, 4320, 30.0, False),
    196: (7680, 4320, 48.0, False),
    197: (7680, 4320, 50.0, False),
    198: (7680, 4320, 60.0, False),
    199: (7680, 4320, 100.0, False),
    200: (7680, 4320, 120.0, False),
    201: (7680, 4320, 24.0, False),   # 64:27
    202: (7680, 4320, 25.0, False),   # 64:27
    203: (7680, 4320, 30.0, False),   # 64:27
    204: (7680, 4320, 48.0, False),   # 64:27
    205: (7680, 4320, 50.0, False),   # 64:27
    206: (7680, 4320, 60.0, False),   # 64:27
    207: (7680, 4320, 100.0, False),  # 64:27
    208: (7680, 4320, 120.0, False),  # 64:27
    209: (10240, 4320, 24.0, False),  # 64:27
    210: (10240, 4320, 25.0, False),  # 64:27
    211: (10240, 4320, 30.0, False),  # 64:27
    212: (10240, 4320, 48.0, False),  # 64:27
    213: (10240, 4320, 50.0, False),  # 64:27
    214: (10240, 4320, 60.0, False),  # 64:27
    215: (10240, 4320, 100.0, False), # 64:27
    216: (10240, 4320, 120.0, False), # 64:27
    217: (4096, 2160, 100.0, False),
    218: (4096, 2160, 120.0, False),
    219: (4096, 2160, 120.0, False),  # 64:27
}


def resolve_vic(vic: int) -> VicResolution | None:
    """Look up a VIC code and return its resolution info, or None if unknown."""
    entry = _VIC_TABLE.get(vic)
    if entry is None:
        return None
    width, height, refresh_hz, interlaced = entry
    return VicResolution(
        vic=vic,
        width=width,
        height=height,
        refresh_hz=refresh_hz,
        interlaced=interlaced,
    )


def _parse_hdr_dynamic_metadata(payload: bytes) -> HdrDynamicMetadata:
    """Parse HDR Dynamic Metadata Data Block payload (after extended tag byte).

    Each type descriptor starts with a byte where bits 7:4 = type_code,
    bits 3:0 = length of type-specific data that follows.
    """
    supported_types: list[int] = []
    pos = 0
    while pos < len(payload):
        type_byte = payload[pos]
        type_code = (type_byte >> 4) & 0x0F
        type_len = type_byte & 0x0F
        supported_types.append(type_code)
        pos += 1 + type_len
    return HdrDynamicMetadata(
        supported_types=supported_types,
        raw_payload=bytes(payload),
    )


def _parse_3d_from_hdmi_vsdb(
    payload: bytes,
    warnings: list[str],
) -> list[Cta3dStructure]:
    """Parse 3D structure data from HDMI VSDB payload (best-effort).

    HDMI 1.4b VSDB layout after OUI(3) + PhysAddr(2) + Flags(1) + MaxTMDS(1):
      payload[7]: bit 7=Latency_Fields_Present, bit 6=I_Latency_Fields_Present,
                  bit 5=HDMI_Video_present, bits 4:0=reserved/CEC stuff
      If Latency_Fields_Present: 2 bytes of video/audio latency
      If I_Latency_Fields_Present: 2 bytes of interlaced video/audio latency
      HDMI_Video section (if HDMI_Video_present):
        Byte 0: bit 7=3D_present, bits 6:5=3D_Multi_present, bits 4:3=Image_Size
        Byte 1: bits 7:5=HDMI_VIC_Len, bits 4:0=HDMI_3D_Len
        Then HDMI_VIC_Len bytes of HDMI VIC data
        Then HDMI_3D_Len bytes of 3D data
    """
    structures: list[Cta3dStructure] = []

    if len(payload) < 8:
        return structures

    flags_byte = payload[7]
    latency_present = bool(flags_byte & 0x80)
    i_latency_present = bool(flags_byte & 0x40)
    hdmi_video_present = bool(flags_byte & 0x20)

    if not hdmi_video_present:
        return structures

    # Calculate offset to HDMI_Video section
    video_offset = 8
    if latency_present:
        video_offset += 2
    if i_latency_present:
        video_offset += 2

    if video_offset + 2 > len(payload):
        return structures

    video_byte0 = payload[video_offset]
    _3d_present = bool(video_byte0 & 0x80)
    _3d_multi_present = (video_byte0 >> 5) & 0x03

    if not _3d_present:
        return structures

    video_byte1 = payload[video_offset + 1]
    hdmi_vic_len = (video_byte1 >> 5) & 0x07
    hdmi_3d_len = video_byte1 & 0x1F

    # 3D data starts after HDMI_VIC data
    _3d_data_offset = video_offset + 2 + hdmi_vic_len
    _3d_data_end = _3d_data_offset + hdmi_3d_len

    if _3d_data_end > len(payload):
        warnings.append(
            f"HDMI VSDB 3D data extends beyond payload "
            f"(need {_3d_data_end}, have {len(payload)})"
        )
        return structures

    # Parse 3D_Structure_ALL if 3D_Multi_present indicates it
    pos = _3d_data_offset
    if _3d_multi_present in (1, 2):
        # 2 bytes of 3D_Structure_ALL
        if pos + 2 > _3d_data_end:
            warnings.append("HDMI VSDB 3D_Structure_ALL truncated")
            return structures
        struct_all = (payload[pos] << 8) | payload[pos + 1]
        pos += 2

        # If _3d_multi_present == 2, there's also a 2-byte 3D_MASK
        if _3d_multi_present == 2:
            if pos + 2 > _3d_data_end:
                warnings.append("HDMI VSDB 3D_MASK truncated")
                return structures
            pos += 2  # Skip mask for now

        # 3D_Structure_ALL: each bit indicates a 3D format for all VICs
        for bit in range(16):
            if struct_all & (1 << bit):
                structures.append(Cta3dStructure(
                    vic_index=-1,  # -1 means "all VICs"
                    structure_type=bit,
                    detail=0,
                ))

    # Parse per-VIC 3D structure list (remaining bytes)
    while pos + 2 <= _3d_data_end:
        byte0 = payload[pos]
        byte1 = payload[pos + 1]
        vic_index = (byte0 >> 4) & 0x0F
        structure_type = byte0 & 0x0F
        detail = (byte1 >> 4) & 0x0F if structure_type >= 8 else 0
        structures.append(Cta3dStructure(
            vic_index=vic_index,
            structure_type=structure_type,
            detail=detail,
        ))
        pos += 2

    return structures


def _parse_hf_vsdb(payload: bytes) -> HfVsdb:
    """
    Parse an HF-VSDB payload (including the 3-byte OUI prefix).

    CTA-861-H / HDMI 2.1 HF-VSDB byte layout (payload offsets):
      [0:3]  OUI (D8 5D C4)
      [3]    Version
      [4]    Max_TMDS_Character_Rate (value * 5 MHz)
      [5]    SCDC_Present(7), RR_Capable(6), ...
      [6]    Max_FRL_Rate(7:4), DC flags(3:0)
      [7]    FAPA(0), ALLM(1), FVA(2), ...
      [8]    VRR_Min(5:0), VRR_Max high bits(7:6)
      [9]    VRR_Max low byte
      [10]   DSC_1p2(7), DSC flags...
      [11]   DSC_MaxSlices etc.
      [12]   DSC_MaxChunkBytes etc.
    """
    if len(payload) < 3:
        raise ValueError("HF-VSDB payload too short for OUI")
    if payload[:3] != OUI_HF_VSDB:
        raise ValueError(
            f"OUI mismatch: expected {OUI_HF_VSDB.hex()}, got {payload[:3].hex()}"
        )
    if len(payload) < 10:
        raise ValueError(
            f"HF-VSDB payload too short: {len(payload)} bytes (need 10)"
        )

    version = payload[3]
    max_tmds_rate_mhz = payload[4] * 5

    # payload[5]: bit 7 = SCDC_Present
    scdc_present = bool(payload[5] & 0x80)

    # payload[6]: bits 7:4 = Max_FRL_Rate
    max_frl_rate = (payload[6] >> 4) & 0x0F

    # payload[7]: bit 1 = ALLM, bit 2 = FVA (VRR related)
    vrr_enabled = bool(payload[7] & 0x01)

    # payload[8]: bits 5:0 = VRR_Min, bits 7:6 = VRR_Max high
    vrr_min_hz = payload[8] & 0x3F
    vrr_max_high = (payload[8] >> 6) & 0x03

    # payload[9]: VRR_Max low byte
    vrr_max_hz = (vrr_max_high << 8) | payload[9]

    # payload[7]: bit 1 = ALLM, bit 0 = FAPA
    allm = bool(payload[7] & 0x02)
    fapa = bool(payload[7] & 0x01)

    # payload[10]: bit 7 = DSC_1p2 (if payload is long enough)
    dsc_1p2 = False
    if len(payload) >= 11:
        dsc_1p2 = bool(payload[10] & 0x80)

    # payload[11]: DSC max slices (bits 3:0)
    dsc_max_slices = 0
    if len(payload) >= 12:
        dsc_max_slices = payload[11] & 0x0F

    # payload[12]: DSC max chunk bytes (bits 5:0) and DSC FRL rate (bits 7:4 of byte 11)
    dsc_max_chunk_bytes = 0
    dsc_frl_rate = 0
    if len(payload) >= 12:
        dsc_frl_rate = (payload[11] >> 4) & 0x0F
    if len(payload) >= 13:
        dsc_max_chunk_bytes = payload[12]

    return HfVsdb(
        raw_payload=payload,
        version=version,
        max_tmds_character_rate_mhz=max_tmds_rate_mhz,
        max_frl_rate=max_frl_rate,
        vrr_min_hz=vrr_min_hz,
        vrr_max_hz=vrr_max_hz,
        vrr_enabled=vrr_enabled,
        dsc_1p2=dsc_1p2,
        scdc_present=scdc_present,
        allm=allm,
        fapa=fapa,
        dsc_max_slices=dsc_max_slices,
        dsc_max_chunk_bytes=dsc_max_chunk_bytes,
        dsc_frl_rate=dsc_frl_rate,
    )


def _parse_hdmi_vsdb(payload: bytes) -> HdmiVsdb:
    """
    Parse an HDMI VSDB payload (including the 3-byte OUI prefix).

    Layout: OUI(3) + PhysAddr(2) + Flags(1) + MaxTMDSClock(1) + ...
    Byte 3: Source Physical Address A.B (A = high nibble, B = low nibble)
    Byte 4: Source Physical Address C.D (C = high nibble, D = low nibble)
    Byte 5: Deep color flags (bit 6=DC_48, bit 5=DC_36, bit 4=DC_30, bit 3=DC_Y444)
    Byte 6: Max TMDS Clock (value * 5 MHz)
    """
    if len(payload) < 3:
        raise ValueError("HDMI VSDB payload too short for OUI")
    if payload[:3] != OUI_HDMI:
        raise ValueError(
            f"OUI mismatch: expected {OUI_HDMI.hex()}, got {payload[:3].hex()}"
        )

    # Source physical address (bytes 3-4)
    source_physical_address = "0.0.0.0"
    if len(payload) >= 5:
        a = (payload[3] >> 4) & 0x0F
        b = payload[3] & 0x0F
        c = (payload[4] >> 4) & 0x0F
        d = payload[4] & 0x0F
        source_physical_address = f"{a}.{b}.{c}.{d}"

    # Deep color flags (byte 5)
    dc_30bit = False
    dc_36bit = False
    dc_48bit = False
    dc_y444 = False
    if len(payload) >= 6:
        dc_byte = payload[5]
        dc_48bit = bool(dc_byte & 0x40)
        dc_36bit = bool(dc_byte & 0x20)
        dc_30bit = bool(dc_byte & 0x10)
        dc_y444 = bool(dc_byte & 0x08)

    max_tmds_clock_mhz = 0
    if len(payload) >= 7:
        max_tmds_clock_mhz = payload[6] * 5

    # Content type flags (byte 8 if present)
    content_type_graphics = False
    content_type_photo = False
    content_type_cinema = False
    content_type_game = False
    if len(payload) >= 9:
        ct = payload[8]
        content_type_graphics = bool(ct & 0x01)
        content_type_photo = bool(ct & 0x02)
        content_type_cinema = bool(ct & 0x04)
        content_type_game = bool(ct & 0x08)

    # Latency fields (bytes 9-12 if latency flag set in byte 7)
    video_latency_ms: int | None = None
    audio_latency_ms: int | None = None
    interlaced_video_latency_ms: int | None = None
    interlaced_audio_latency_ms: int | None = None
    if len(payload) >= 8 and (payload[7] & 0x80):  # Latency_Fields_Present
        if len(payload) >= 11:
            vl = payload[9]
            al = payload[10]
            video_latency_ms = (vl - 1) * 2 if vl > 0 else None
            audio_latency_ms = (al - 1) * 2 if al > 0 else None
        if len(payload) >= 8 and (payload[7] & 0x40) and len(payload) >= 13:  # I_Latency_Fields_Present
                ivl = payload[11]
                ial = payload[12]
                interlaced_video_latency_ms = (ivl - 1) * 2 if ivl > 0 else None
                interlaced_audio_latency_ms = (ial - 1) * 2 if ial > 0 else None

    return HdmiVsdb(
        raw_payload=payload,
        max_tmds_clock_mhz=max_tmds_clock_mhz,
        source_physical_address=source_physical_address,
        dc_30bit=dc_30bit,
        dc_36bit=dc_36bit,
        dc_48bit=dc_48bit,
        dc_y444=dc_y444,
        content_type_graphics=content_type_graphics,
        content_type_photo=content_type_photo,
        content_type_cinema=content_type_cinema,
        content_type_game=content_type_game,
        video_latency_ms=video_latency_ms,
        audio_latency_ms=audio_latency_ms,
        interlaced_video_latency_ms=interlaced_video_latency_ms,
        interlaced_audio_latency_ms=interlaced_audio_latency_ms,
    )


def _parse_video_data_block(payload: bytes) -> list[ShortVideoDescriptor]:
    """Parse a Video Data Block payload into Short Video Descriptors."""
    svds: list[ShortVideoDescriptor] = []
    for b in payload:
        if b >= 128:
            # For VIC 128-255 (CTA-861-H+), the full byte is the VIC
            # But also check: if bit 7 is set and bits 6:0 give a VIC in 1-127,
            # that means native flag + VIC.  VIC >= 128 only when the full byte
            # is used (no native bit).
            vic = b & 0x7F
            if vic == 0:
                # Full byte is the VIC (128-255 range)
                vic = b
                native = False
            else:
                # Bit 7 = native flag, bits 6:0 = VIC (1-127)
                native = True
        else:
            vic = b & 0x7F
            native = False
        if vic > 0:
            svds.append(ShortVideoDescriptor(vic=vic, native=native))
    return svds


def _parse_hdr_static_metadata(payload: bytes) -> HdrStaticMetadata:
    """Parse HDR Static Metadata Data Block payload (after extended tag byte)."""
    if len(payload) < 2:
        raise ValueError(
            f"HDR Static Metadata payload too short: {len(payload)} bytes (need 2)"
        )
    eotf_byte = payload[0]
    smdt_byte = payload[1]

    return HdrStaticMetadata(
        eotf_sdr=bool(eotf_byte & 0x01),
        eotf_hdr=bool(eotf_byte & 0x02),
        eotf_pq=bool(eotf_byte & 0x04),
        eotf_hlg=bool(eotf_byte & 0x08),
        static_metadata_type1=bool(smdt_byte & 0x01),
        max_luminance=payload[2] if len(payload) > 2 else None,
        max_frame_avg_luminance=payload[3] if len(payload) > 3 else None,
        min_luminance=payload[4] if len(payload) > 4 else None,
    )


def _parse_colorimetry(payload: bytes) -> ColorimetryData:
    """Parse Colorimetry Data Block payload (after extended tag byte)."""
    if len(payload) < 2:
        raise ValueError(
            f"Colorimetry payload too short: {len(payload)} bytes (need 2)"
        )
    byte0 = payload[0]
    byte1 = payload[1]

    return ColorimetryData(
        bt2020_rgb=bool(byte0 & 0x80),
        bt2020_ycc=bool(byte0 & 0x40),
        dci_p3=bool(byte1 & 0x80),
        raw_payload=bytes(payload),
    )


def _parse_audio_data_block(payload: bytes) -> list[ShortAudioDescriptor]:
    """Parse an Audio Data Block payload into Short Audio Descriptors (3 bytes each)."""
    sads: list[ShortAudioDescriptor] = []
    for i in range(0, len(payload) - 2, 3):
        sad_bytes = payload[i:i + 3]
        format_code = (sad_bytes[0] >> 3) & 0x0F
        max_channels = (sad_bytes[0] & 0x07) + 1
        sr_byte = sad_bytes[1]
        sample_rates = [
            rate for bit, rate in enumerate(_SAMPLE_RATES_KHZ)
            if sr_byte & (1 << bit)
        ]

        # Parse byte 2 (3rd byte) based on format code
        byte2 = sad_bytes[2]
        bit_depths: list[int] = []
        max_bitrate_kbps: int | None = None

        if format_code == 1:
            # LPCM: bit depth flags
            if byte2 & 0x01:
                bit_depths.append(16)
            if byte2 & 0x02:
                bit_depths.append(20)
            if byte2 & 0x04:
                bit_depths.append(24)
        elif 2 <= format_code <= 8:
            # Compressed formats: max bitrate = byte2 * 8 kbps
            max_bitrate_kbps = byte2 * 8
        elif 9 <= format_code <= 13:
            # Format-dependent: store raw value
            max_bitrate_kbps = byte2

        sads.append(ShortAudioDescriptor(
            format_code=format_code,
            max_channels=max_channels,
            sample_rates_khz=sample_rates,
            raw=bytes(sad_bytes),
            max_bitrate_kbps=max_bitrate_kbps,
            bit_depths=bit_depths,
        ))
    return sads


def _parse_speaker_allocation(payload: bytes) -> SpeakerAllocation:
    """Parse a Speaker Allocation Data Block payload."""
    if len(payload) < 1:
        raise ValueError("Speaker Allocation payload too short")
    byte0 = payload[0]
    return SpeakerAllocation(
        raw_payload=bytes(payload),
        fl_fr=bool(byte0 & 0x01),
        lfe=bool(byte0 & 0x02),
        fc=bool(byte0 & 0x04),
        bl_br=bool(byte0 & 0x08),
        bc=bool(byte0 & 0x10),
        flc_frc=bool(byte0 & 0x20),
        rlc_rrc=bool(byte0 & 0x40),
    )


def _parse_video_capability(payload: bytes) -> VideoCapability:
    """Parse a Video Capability Data Block payload (after extended tag byte)."""
    if len(payload) < 1:
        raise ValueError("Video Capability payload too short")
    byte0 = payload[0]
    return VideoCapability(
        selectable_ycc_quantization=bool(byte0 & 0x80),
        selectable_rgb_quantization=bool(byte0 & 0x40),
        raw_byte=byte0,
        ce_overunderscan=byte0 & 0x03,
        it_overunderscan=(byte0 >> 2) & 0x03,
        pt_overunderscan=(byte0 >> 4) & 0x03,
    )


def _parse_y420_capability_map(payload: bytes) -> Y420CapabilityMap:
    """Parse a YCbCr 4:2:0 Capability Map payload (after extended tag byte)."""
    indices: list[int] = []
    for byte_idx, b in enumerate(payload):
        for bit in range(8):
            if b & (1 << bit):
                indices.append(byte_idx * 8 + bit)
    return Y420CapabilityMap(
        svd_indices=indices,
        raw_payload=bytes(payload),
    )


def _parse_amd_vsdb(payload: bytes) -> AmdVsdb:
    """Parse an AMD FreeSync VSDB payload (including the 3-byte OUI prefix)."""
    if len(payload) < 7:
        raise ValueError(
            f"AMD VSDB payload too short: {len(payload)} bytes (need 7)"
        )
    return AmdVsdb(
        raw_payload=bytes(payload),
        version=payload[3],
        min_refresh_rate_hz=payload[5],
        max_refresh_rate_hz=payload[6],
    )


def _parse_dolby_vision_vsvdb(payload: bytes) -> DolbyVisionVsdb:
    """Parse a Dolby Vision VSVDB payload (after extended tag byte).

    Payload layout: OUI(3) + data...
    Version is in bits 7:5 of the byte after OUI (payload[3]).
    """
    if len(payload) < 4:
        raise ValueError(
            f"Dolby Vision VSVDB payload too short: {len(payload)} bytes (need 4)"
        )
    version = (payload[3] >> 5) & 0x07

    profile: DolbyVisionProfile | None = None

    # Parse extended profile data if payload is long enough
    if len(payload) >= 7:
        # Version 0 layout (also used as base for version 1+):
        # payload[3]: bits 7:5 = version, bit 0 = supports_global_dimming
        # payload[4]: bits 7:4 = DM version
        # payload[5]: backlight min
        # payload[6]: backlight max
        supports_global_dimming = bool(payload[3] & 0x01)
        dm_version = (payload[4] >> 4) & 0x0F
        backlight_min = payload[5]
        backlight_max = payload[6]

        # Extract target luminance and color primaries from remaining bytes
        target_min_pq = 0
        target_max_pq = 0
        red_x = 0
        red_y = 0
        green_x = 0
        green_y = 0
        blue_x = 0
        blue_y = 0

        if len(payload) >= 15:
            # Version 1+ has more detailed fields in bytes 7-14
            target_min_pq = (payload[7] << 4) | ((payload[8] >> 4) & 0x0F)
            target_max_pq = ((payload[8] & 0x0F) << 8) | payload[9]
            red_x = payload[10]
            red_y = payload[11]
            green_x = payload[12]
            green_y = payload[13]
            blue_x = payload[14] if len(payload) > 14 else 0
            blue_y = payload[15] if len(payload) > 15 else 0

        profile = DolbyVisionProfile(
            version=version,
            supports_global_dimming=supports_global_dimming,
            dm_version=dm_version,
            backlight_min=backlight_min,
            backlight_max=backlight_max,
            target_min_pq=target_min_pq,
            target_max_pq=target_max_pq,
            red_x=red_x,
            red_y=red_y,
            green_x=green_x,
            green_y=green_y,
            blue_x=blue_x,
            blue_y=blue_y,
        )

    return DolbyVisionVsdb(
        raw_payload=bytes(payload),
        version=version,
        profile=profile,
    )


def parse_cta_block(block: bytes) -> CtaBlock:
    """
    Parse a 128-byte CTA-861 extension block.

    Raises ValueError on checksum failure or wrong block tag.
    """
    if len(block) != BLOCK_SIZE:
        raise ValueError(f"CTA block must be {BLOCK_SIZE} bytes, got {len(block)}")

    if block[0] != 0x02:
        raise ValueError(f"Not a CTA-861 block: tag=0x{block[0]:02X}")

    if not validate_checksum(block):
        raise ValueError(f"CTA block checksum invalid: stored=0x{block[127]:02X}")

    revision = block[1]
    dtd_offset = block[2]

    hdmi_vsdb: HdmiVsdb | None = None
    hf_vsdb: HfVsdb | None = None
    other_vsdbs: list[bytes] = []
    video_data_block: list[ShortVideoDescriptor] = []
    audio_data_block: list[ShortAudioDescriptor] = []
    speaker_allocation: SpeakerAllocation | None = None
    video_capability: VideoCapability | None = None
    y420_capability_map: Y420CapabilityMap | None = None
    amd_vsdb: AmdVsdb | None = None
    dolby_vision_vsdb: DolbyVisionVsdb | None = None
    hdr_static: HdrStaticMetadata | None = None
    hdr_dynamic: HdrDynamicMetadata | None = None
    colorimetry: ColorimetryData | None = None
    detailed_timings: list[DetailedTiming] = []
    cta_3d_structures: list[Cta3dStructure] = []
    warnings: list[str] = []

    # Data block collection spans bytes 4 .. dtd_offset-1
    pos = 4
    while pos < dtd_offset and pos < BLOCK_SIZE:
        header_byte = block[pos]
        tag = (header_byte >> 5) & 0x07
        length = header_byte & 0x1F

        payload_start = pos + 1
        payload_end = payload_start + length

        if payload_end > BLOCK_SIZE:
            break

        payload = block[payload_start:payload_end]

        if tag == TAG_VSDB and length >= 3:
            oui = payload[:3]
            if oui == OUI_HF_VSDB:
                try:
                    hf_vsdb = _parse_hf_vsdb(payload)
                except ValueError as e:
                    warnings.append(f"Failed to parse HF-VSDB: {e}")
            elif oui == OUI_HDMI:
                try:
                    hdmi_vsdb = _parse_hdmi_vsdb(payload)
                except ValueError as e:
                    warnings.append(f"Failed to parse HDMI VSDB: {e}")
            elif oui == OUI_AMD:
                try:
                    amd_vsdb = _parse_amd_vsdb(payload)
                except ValueError as e:
                    warnings.append(f"Failed to parse AMD VSDB: {e}")
            else:
                other_vsdbs.append(bytes(payload))
                warnings.append(
                    f"Unrecognized VSDB with OUI {oui.hex()}, "
                    f"{len(payload)} bytes (passthrough)"
                )
        elif tag == TAG_AUDIO and length >= 3:
            audio_data_block = _parse_audio_data_block(payload)
        elif tag == TAG_VIDEO and length > 0:
            video_data_block = _parse_video_data_block(payload)
        elif tag == TAG_SPEAKER and length >= 1:
            try:
                speaker_allocation = _parse_speaker_allocation(payload)
            except ValueError as e:
                warnings.append(f"Failed to parse Speaker Allocation: {e}")
        elif tag == TAG_EXTENDED and length >= 2:
            ext_tag = payload[0]
            ext_payload = payload[1:]
            if ext_tag == EXT_TAG_VIDEO_CAPABILITY:
                try:
                    video_capability = _parse_video_capability(ext_payload)
                except ValueError as e:
                    warnings.append(f"Failed to parse Video Capability: {e}")
            elif ext_tag == EXT_TAG_VSVDB and len(ext_payload) >= 3:
                vsvdb_oui = ext_payload[:3]
                if vsvdb_oui == OUI_DOLBY:
                    try:
                        dolby_vision_vsdb = _parse_dolby_vision_vsvdb(ext_payload)
                    except ValueError as e:
                        warnings.append(f"Failed to parse Dolby Vision VSVDB: {e}")
            elif ext_tag == EXT_TAG_Y420_CAP_MAP:
                y420_capability_map = _parse_y420_capability_map(ext_payload)
            elif ext_tag == EXT_TAG_HDR_STATIC:
                try:
                    hdr_static = _parse_hdr_static_metadata(ext_payload)
                except ValueError as e:
                    warnings.append(f"Failed to parse HDR Static Metadata: {e}")
            elif ext_tag == EXT_TAG_HDR_DYNAMIC:
                try:
                    hdr_dynamic = _parse_hdr_dynamic_metadata(ext_payload)
                except (ValueError, IndexError) as e:
                    warnings.append(f"Failed to parse HDR Dynamic Metadata: {e}")
            elif ext_tag == EXT_TAG_COLORIMETRY:
                try:
                    colorimetry = _parse_colorimetry(ext_payload)
                except ValueError as e:
                    warnings.append(f"Failed to parse Colorimetry: {e}")

        pos = payload_end

    # Parse DTDs from the DTD area (dtd_offset .. byte 126)
    dtd_pos = dtd_offset
    while dtd_pos + 18 <= 127:
        desc = block[dtd_pos:dtd_pos + 18]
        # A DTD has non-zero pixel clock (bytes 0-1)
        if desc[0] == 0 and desc[1] == 0:
            break
        try:
            detailed_timings.append(_parse_detailed_timing(desc))
        except (ValueError, IndexError) as e:
            warnings.append(f"Failed to parse CTA DTD at offset {dtd_pos}: {e}")
        dtd_pos += 18

    # Parse 3D structures from HDMI VSDB (if present)
    if hdmi_vsdb is not None:
        try:
            cta_3d_structures = _parse_3d_from_hdmi_vsdb(
                hdmi_vsdb.raw_payload, warnings
            )
        except (ValueError, IndexError) as e:
            warnings.append(f"Failed to parse 3D structures from HDMI VSDB: {e}")

    # VRR logical validation
    if hf_vsdb is not None:
        if (hf_vsdb.vrr_min_hz > hf_vsdb.vrr_max_hz
                and hf_vsdb.vrr_min_hz != 0 and hf_vsdb.vrr_max_hz != 0):
            warnings.append(
                f"VRR range invalid: min ({hf_vsdb.vrr_min_hz} Hz) "
                f"> max ({hf_vsdb.vrr_max_hz} Hz)"
            )
        if hf_vsdb.vrr_min_hz > 0 and hf_vsdb.vrr_min_hz < 24:
            warnings.append(
                f"VRR min ({hf_vsdb.vrr_min_hz} Hz) below HDMI 2.1 "
                f"recommended minimum (24 Hz)"
            )
        if hf_vsdb.vrr_max_hz > 480:
            warnings.append(
                f"VRR max ({hf_vsdb.vrr_max_hz} Hz) exceeds HDMI 2.1 "
                f"recommended maximum (480 Hz)"
            )

    # TMDS cross-check
    if (
        hf_vsdb is not None
        and hdmi_vsdb is not None
        and hf_vsdb.max_tmds_character_rate_mhz > 0
        and hdmi_vsdb.max_tmds_clock_mhz > 0
        and hf_vsdb.max_tmds_character_rate_mhz < hdmi_vsdb.max_tmds_clock_mhz
    ):
            warnings.append(
                f"TMDS rate inconsistency: HF-VSDB "
                f"({hf_vsdb.max_tmds_character_rate_mhz} MHz) < HDMI VSDB "
                f"({hdmi_vsdb.max_tmds_clock_mhz} MHz)"
            )

    return CtaBlock(
        raw=block,
        revision=revision,
        hdmi_vsdb=hdmi_vsdb,
        hf_vsdb=hf_vsdb,
        other_vsdbs=other_vsdbs,
        video_data_block=video_data_block,
        audio_data_block=audio_data_block,
        speaker_allocation=speaker_allocation,
        video_capability=video_capability,
        y420_capability_map=y420_capability_map,
        amd_vsdb=amd_vsdb,
        dolby_vision_vsdb=dolby_vision_vsdb,
        hdr_static=hdr_static,
        hdr_dynamic=hdr_dynamic,
        colorimetry=colorimetry,
        detailed_timings=detailed_timings,
        cta_3d_structures=cta_3d_structures,
        parse_warnings=warnings,
    )
