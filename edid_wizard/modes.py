"""CTA-861 video formats and VESA DMT timings shared by readers and generators.

All counts describe a full frame. The frequency column gives the nominal field
rate (DMT 0Fh is 43 frames/s, about 87 fields/s). Use actual_refresh_hz for the
rate at the listed clock. A pixel-repeated signal uses transmitted sample counts
and their corresponding clock. Border intervals are included in porch lengths.

Numeric references
* CTA-861-I Tables 1–3 and 15–16. Timing profiles checked against Linux DRM and edid-decode.
  https://codebrowser.dev/linux/linux/drivers/gpu/drm/drm_edid.c.html
  https://android.googlesource.com/platform/external/edid-decode/+/2bdd37f940d987e84b8091101e20f0218db21bdd/parse-cta-block.cpp
* VESA DMT 1.0 Rev. 13, https://glenwing.github.io/docs/VESA-DMT-1.13.pdf
  The standard specifies positive H/V sync for 52h (p. 89), 1474 lines for
  43h (p. 88) and 1525 for 4Bh (p. 97) where other published tables differ.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from types import MappingProxyType

__all__ = [
    "CTA_MODES", "DMT_MODES", "DMT_STANDARD_CODES", "ESTABLISHED_III", "VIC_TABLE", "VideoMode",
    "cta_avi_pr_codes", "cta_timing_variants", "dmt_id_from_standard",
]


@dataclass(frozen=True, slots=True)
class VideoMode:
    """One standard signal. Aspect describes the picture, including non-square pixels."""

    code: int
    width: int
    height: int
    refresh_hz: float
    aspect: str
    pixel_clock_khz: int
    h_total: int
    h_front_porch: int
    h_sync_width: int
    v_total: int
    v_front_porch: int
    v_sync_width: int
    h_sync_positive: bool
    v_sync_positive: bool
    interlaced: bool = False
    pixel_repetition: int = 1
    reduced_blanking: bool = False

    @property
    def h_blanking(self) -> int:
        return self.h_total - self.width

    @property
    def v_blanking(self) -> int:
        return self.v_total - self.height

    @property
    def h_back_porch(self) -> int:
        return self.h_blanking - self.h_front_porch - self.h_sync_width

    @property
    def v_back_porch(self) -> int:
        return self.v_blanking - self.v_front_porch - self.v_sync_width

    @property
    def h_rate_khz(self) -> float:
        return self.pixel_clock_khz / self.h_total

    @property
    def actual_refresh_hz(self) -> float:
        return self.pixel_clock_khz * (2000 if self.interlaced else 1000) / (self.h_total * self.v_total)


def _index(*modes: VideoMode) -> MappingProxyType[int, VideoMode]:
    return MappingProxyType({mode.code: mode for mode in modes})


# Each axis uses total, front porch and sync width. The final booleans are H and V polarity.
CTA_MODES = _index(
    VideoMode(1, 640, 480, 60, "4:3", 25175, 800, 16, 96, 525, 10, 2, False, False),
    VideoMode(2, 720, 480, 60, "4:3", 27000, 858, 16, 62, 525, 9, 6, False, False),
    VideoMode(3, 720, 480, 60, "16:9", 27000, 858, 16, 62, 525, 9, 6, False, False),
    VideoMode(4, 1280, 720, 60, "16:9", 74250, 1650, 110, 40, 750, 5, 5, True, True),
    VideoMode(5, 1920, 1080, 60, "16:9", 74250, 2200, 88, 44, 1125, 4, 10, True, True, interlaced=True),
    VideoMode(
        6, 1440, 480, 60, "4:3", 27000, 1716, 38, 124, 525, 8, 6, False, False,
        interlaced=True, pixel_repetition=2,
    ),
    VideoMode(
        7, 1440, 480, 60, "16:9", 27000, 1716, 38, 124, 525, 8, 6, False, False,
        interlaced=True, pixel_repetition=2,
    ),
    VideoMode(8, 1440, 240, 60, "4:3", 27000, 1716, 38, 124, 262, 4, 3, False, False, pixel_repetition=2),
    VideoMode(9, 1440, 240, 60, "16:9", 27000, 1716, 38, 124, 262, 4, 3, False, False, pixel_repetition=2),
    VideoMode(10, 2880, 480, 60, "4:3", 54000, 3432, 76, 248, 525, 8, 6, False, False, interlaced=True),
    VideoMode(11, 2880, 480, 60, "16:9", 54000, 3432, 76, 248, 525, 8, 6, False, False, interlaced=True),
    VideoMode(12, 2880, 240, 60, "4:3", 54000, 3432, 76, 248, 262, 4, 3, False, False),
    VideoMode(13, 2880, 240, 60, "16:9", 54000, 3432, 76, 248, 262, 4, 3, False, False),
    VideoMode(14, 1440, 480, 60, "4:3", 54000, 1716, 32, 124, 525, 9, 6, False, False),
    VideoMode(15, 1440, 480, 60, "16:9", 54000, 1716, 32, 124, 525, 9, 6, False, False),
    VideoMode(16, 1920, 1080, 60, "16:9", 148500, 2200, 88, 44, 1125, 4, 5, True, True),
    VideoMode(17, 720, 576, 50, "4:3", 27000, 864, 12, 64, 625, 5, 5, False, False),
    VideoMode(18, 720, 576, 50, "16:9", 27000, 864, 12, 64, 625, 5, 5, False, False),
    VideoMode(19, 1280, 720, 50, "16:9", 74250, 1980, 440, 40, 750, 5, 5, True, True),
    VideoMode(20, 1920, 1080, 50, "16:9", 74250, 2640, 528, 44, 1125, 4, 10, True, True, interlaced=True),
    VideoMode(
        21, 1440, 576, 50, "4:3", 27000, 1728, 24, 126, 625, 4, 6, False, False,
        interlaced=True, pixel_repetition=2,
    ),
    VideoMode(
        22, 1440, 576, 50, "16:9", 27000, 1728, 24, 126, 625, 4, 6, False, False,
        interlaced=True, pixel_repetition=2,
    ),
    VideoMode(23, 1440, 288, 50, "4:3", 27000, 1728, 24, 126, 312, 2, 3, False, False, pixel_repetition=2),
    VideoMode(24, 1440, 288, 50, "16:9", 27000, 1728, 24, 126, 312, 2, 3, False, False, pixel_repetition=2),
    VideoMode(25, 2880, 576, 50, "4:3", 54000, 3456, 48, 252, 625, 4, 6, False, False, interlaced=True),
    VideoMode(26, 2880, 576, 50, "16:9", 54000, 3456, 48, 252, 625, 4, 6, False, False, interlaced=True),
    VideoMode(27, 2880, 288, 50, "4:3", 54000, 3456, 48, 252, 312, 2, 3, False, False),
    VideoMode(28, 2880, 288, 50, "16:9", 54000, 3456, 48, 252, 312, 2, 3, False, False),
    VideoMode(29, 1440, 576, 50, "4:3", 54000, 1728, 24, 128, 625, 5, 5, False, False),
    VideoMode(30, 1440, 576, 50, "16:9", 54000, 1728, 24, 128, 625, 5, 5, False, False),
    VideoMode(31, 1920, 1080, 50, "16:9", 148500, 2640, 528, 44, 1125, 4, 5, True, True),
    VideoMode(32, 1920, 1080, 24, "16:9", 74250, 2750, 638, 44, 1125, 4, 5, True, True),
    VideoMode(33, 1920, 1080, 25, "16:9", 74250, 2640, 528, 44, 1125, 4, 5, True, True),
    VideoMode(34, 1920, 1080, 30, "16:9", 74250, 2200, 88, 44, 1125, 4, 5, True, True),
    VideoMode(35, 2880, 480, 60, "4:3", 108000, 3432, 64, 248, 525, 9, 6, False, False),
    VideoMode(36, 2880, 480, 60, "16:9", 108000, 3432, 64, 248, 525, 9, 6, False, False),
    VideoMode(37, 2880, 576, 50, "4:3", 108000, 3456, 48, 256, 625, 5, 5, False, False),
    VideoMode(38, 2880, 576, 50, "16:9", 108000, 3456, 48, 256, 625, 5, 5, False, False),
    VideoMode(39, 1920, 1080, 50, "16:9", 72000, 2304, 32, 168, 1250, 46, 10, True, False, interlaced=True),
    VideoMode(40, 1920, 1080, 100, "16:9", 148500, 2640, 528, 44, 1125, 4, 10, True, True, interlaced=True),
    VideoMode(41, 1280, 720, 100, "16:9", 148500, 1980, 440, 40, 750, 5, 5, True, True),
    VideoMode(42, 720, 576, 100, "4:3", 54000, 864, 12, 64, 625, 5, 5, False, False),
    VideoMode(43, 720, 576, 100, "16:9", 54000, 864, 12, 64, 625, 5, 5, False, False),
    VideoMode(
        44, 1440, 576, 100, "4:3", 54000, 1728, 24, 126, 625, 4, 6, False, False,
        interlaced=True, pixel_repetition=2,
    ),
    VideoMode(
        45, 1440, 576, 100, "16:9", 54000, 1728, 24, 126, 625, 4, 6, False, False,
        interlaced=True, pixel_repetition=2,
    ),
    VideoMode(46, 1920, 1080, 120, "16:9", 148500, 2200, 88, 44, 1125, 4, 10, True, True, interlaced=True),
    VideoMode(47, 1280, 720, 120, "16:9", 148500, 1650, 110, 40, 750, 5, 5, True, True),
    VideoMode(48, 720, 480, 120, "4:3", 54000, 858, 16, 62, 525, 9, 6, False, False),
    VideoMode(49, 720, 480, 120, "16:9", 54000, 858, 16, 62, 525, 9, 6, False, False),
    VideoMode(
        50, 1440, 480, 120, "4:3", 54000, 1716, 38, 124, 525, 8, 6, False, False,
        interlaced=True, pixel_repetition=2,
    ),
    VideoMode(
        51, 1440, 480, 120, "16:9", 54000, 1716, 38, 124, 525, 8, 6, False, False,
        interlaced=True, pixel_repetition=2,
    ),
    VideoMode(52, 720, 576, 200, "4:3", 108000, 864, 12, 64, 625, 5, 5, False, False),
    VideoMode(53, 720, 576, 200, "16:9", 108000, 864, 12, 64, 625, 5, 5, False, False),
    VideoMode(
        54, 1440, 576, 200, "4:3", 108000, 1728, 24, 126, 625, 4, 6, False, False,
        interlaced=True, pixel_repetition=2,
    ),
    VideoMode(
        55, 1440, 576, 200, "16:9", 108000, 1728, 24, 126, 625, 4, 6, False, False,
        interlaced=True, pixel_repetition=2,
    ),
    VideoMode(56, 720, 480, 240, "4:3", 108000, 858, 16, 62, 525, 9, 6, False, False),
    VideoMode(57, 720, 480, 240, "16:9", 108000, 858, 16, 62, 525, 9, 6, False, False),
    VideoMode(
        58, 1440, 480, 240, "4:3", 108000, 1716, 38, 124, 525, 8, 6, False, False,
        interlaced=True, pixel_repetition=2,
    ),
    VideoMode(
        59, 1440, 480, 240, "16:9", 108000, 1716, 38, 124, 525, 8, 6, False, False,
        interlaced=True, pixel_repetition=2,
    ),
    VideoMode(60, 1280, 720, 24, "16:9", 59400, 3300, 1760, 40, 750, 5, 5, True, True),
    VideoMode(61, 1280, 720, 25, "16:9", 74250, 3960, 2420, 40, 750, 5, 5, True, True),
    VideoMode(62, 1280, 720, 30, "16:9", 74250, 3300, 1760, 40, 750, 5, 5, True, True),
    VideoMode(63, 1920, 1080, 120, "16:9", 297000, 2200, 88, 44, 1125, 4, 5, True, True),
    VideoMode(64, 1920, 1080, 100, "16:9", 297000, 2640, 528, 44, 1125, 4, 5, True, True),
    VideoMode(65, 1280, 720, 24, "64:27", 59400, 3300, 1760, 40, 750, 5, 5, True, True),
    VideoMode(66, 1280, 720, 25, "64:27", 74250, 3960, 2420, 40, 750, 5, 5, True, True),
    VideoMode(67, 1280, 720, 30, "64:27", 74250, 3300, 1760, 40, 750, 5, 5, True, True),
    VideoMode(68, 1280, 720, 50, "64:27", 74250, 1980, 440, 40, 750, 5, 5, True, True),
    VideoMode(69, 1280, 720, 60, "64:27", 74250, 1650, 110, 40, 750, 5, 5, True, True),
    VideoMode(70, 1280, 720, 100, "64:27", 148500, 1980, 440, 40, 750, 5, 5, True, True),
    VideoMode(71, 1280, 720, 120, "64:27", 148500, 1650, 110, 40, 750, 5, 5, True, True),
    VideoMode(72, 1920, 1080, 24, "64:27", 74250, 2750, 638, 44, 1125, 4, 5, True, True),
    VideoMode(73, 1920, 1080, 25, "64:27", 74250, 2640, 528, 44, 1125, 4, 5, True, True),
    VideoMode(74, 1920, 1080, 30, "64:27", 74250, 2200, 88, 44, 1125, 4, 5, True, True),
    VideoMode(75, 1920, 1080, 50, "64:27", 148500, 2640, 528, 44, 1125, 4, 5, True, True),
    VideoMode(76, 1920, 1080, 60, "64:27", 148500, 2200, 88, 44, 1125, 4, 5, True, True),
    VideoMode(77, 1920, 1080, 100, "64:27", 297000, 2640, 528, 44, 1125, 4, 5, True, True),
    VideoMode(78, 1920, 1080, 120, "64:27", 297000, 2200, 88, 44, 1125, 4, 5, True, True),
    VideoMode(79, 1680, 720, 24, "64:27", 59400, 3300, 1360, 40, 750, 5, 5, True, True),
    VideoMode(80, 1680, 720, 25, "64:27", 59400, 3168, 1228, 40, 750, 5, 5, True, True),
    VideoMode(81, 1680, 720, 30, "64:27", 59400, 2640, 700, 40, 750, 5, 5, True, True),
    VideoMode(82, 1680, 720, 50, "64:27", 82500, 2200, 260, 40, 750, 5, 5, True, True),
    VideoMode(83, 1680, 720, 60, "64:27", 99000, 2200, 260, 40, 750, 5, 5, True, True),
    VideoMode(84, 1680, 720, 100, "64:27", 165000, 2000, 60, 40, 825, 5, 5, True, True),
    VideoMode(85, 1680, 720, 120, "64:27", 198000, 2000, 60, 40, 825, 5, 5, True, True),
    VideoMode(86, 2560, 1080, 24, "64:27", 99000, 3750, 998, 44, 1100, 4, 5, True, True),
    VideoMode(87, 2560, 1080, 25, "64:27", 90000, 3200, 448, 44, 1125, 4, 5, True, True),
    VideoMode(88, 2560, 1080, 30, "64:27", 118800, 3520, 768, 44, 1125, 4, 5, True, True),
    VideoMode(89, 2560, 1080, 50, "64:27", 185625, 3300, 548, 44, 1125, 4, 5, True, True),
    VideoMode(90, 2560, 1080, 60, "64:27", 198000, 3000, 248, 44, 1100, 4, 5, True, True),
    VideoMode(91, 2560, 1080, 100, "64:27", 371250, 2970, 218, 44, 1250, 4, 5, True, True),
    VideoMode(92, 2560, 1080, 120, "64:27", 495000, 3300, 548, 44, 1250, 4, 5, True, True),
    VideoMode(93, 3840, 2160, 24, "16:9", 297000, 5500, 1276, 88, 2250, 8, 10, True, True),
    VideoMode(94, 3840, 2160, 25, "16:9", 297000, 5280, 1056, 88, 2250, 8, 10, True, True),
    VideoMode(95, 3840, 2160, 30, "16:9", 297000, 4400, 176, 88, 2250, 8, 10, True, True),
    VideoMode(96, 3840, 2160, 50, "16:9", 594000, 5280, 1056, 88, 2250, 8, 10, True, True),
    VideoMode(97, 3840, 2160, 60, "16:9", 594000, 4400, 176, 88, 2250, 8, 10, True, True),
    VideoMode(98, 4096, 2160, 24, "256:135", 297000, 5500, 1020, 88, 2250, 8, 10, True, True),
    VideoMode(99, 4096, 2160, 25, "256:135", 297000, 5280, 968, 88, 2250, 8, 10, True, True),
    VideoMode(100, 4096, 2160, 30, "256:135", 297000, 4400, 88, 88, 2250, 8, 10, True, True),
    VideoMode(101, 4096, 2160, 50, "256:135", 594000, 5280, 968, 88, 2250, 8, 10, True, True),
    VideoMode(102, 4096, 2160, 60, "256:135", 594000, 4400, 88, 88, 2250, 8, 10, True, True),
    VideoMode(103, 3840, 2160, 24, "64:27", 297000, 5500, 1276, 88, 2250, 8, 10, True, True),
    VideoMode(104, 3840, 2160, 25, "64:27", 297000, 5280, 1056, 88, 2250, 8, 10, True, True),
    VideoMode(105, 3840, 2160, 30, "64:27", 297000, 4400, 176, 88, 2250, 8, 10, True, True),
    VideoMode(106, 3840, 2160, 50, "64:27", 594000, 5280, 1056, 88, 2250, 8, 10, True, True),
    VideoMode(107, 3840, 2160, 60, "64:27", 594000, 4400, 176, 88, 2250, 8, 10, True, True),
    VideoMode(108, 1280, 720, 48, "16:9", 90000, 2500, 960, 40, 750, 5, 5, True, True),
    VideoMode(109, 1280, 720, 48, "64:27", 90000, 2500, 960, 40, 750, 5, 5, True, True),
    VideoMode(110, 1680, 720, 48, "64:27", 99000, 2750, 810, 40, 750, 5, 5, True, True),
    VideoMode(111, 1920, 1080, 48, "16:9", 148500, 2750, 638, 44, 1125, 4, 5, True, True),
    VideoMode(112, 1920, 1080, 48, "64:27", 148500, 2750, 638, 44, 1125, 4, 5, True, True),
    VideoMode(113, 2560, 1080, 48, "64:27", 198000, 3750, 998, 44, 1100, 4, 5, True, True),
    VideoMode(114, 3840, 2160, 48, "16:9", 594000, 5500, 1276, 88, 2250, 8, 10, True, True),
    VideoMode(115, 4096, 2160, 48, "256:135", 594000, 5500, 1020, 88, 2250, 8, 10, True, True),
    VideoMode(116, 3840, 2160, 48, "64:27", 594000, 5500, 1276, 88, 2250, 8, 10, True, True),
    VideoMode(117, 3840, 2160, 100, "16:9", 1188000, 5280, 1056, 88, 2250, 8, 10, True, True),
    VideoMode(118, 3840, 2160, 120, "16:9", 1188000, 4400, 176, 88, 2250, 8, 10, True, True),
    VideoMode(119, 3840, 2160, 100, "64:27", 1188000, 5280, 1056, 88, 2250, 8, 10, True, True),
    VideoMode(120, 3840, 2160, 120, "64:27", 1188000, 4400, 176, 88, 2250, 8, 10, True, True),
    VideoMode(121, 5120, 2160, 24, "64:27", 396000, 7500, 1996, 88, 2200, 8, 10, True, True),
    VideoMode(122, 5120, 2160, 25, "64:27", 396000, 7200, 1696, 88, 2200, 8, 10, True, True),
    VideoMode(123, 5120, 2160, 30, "64:27", 396000, 6000, 664, 88, 2200, 8, 10, True, True),
    VideoMode(124, 5120, 2160, 48, "64:27", 742500, 6250, 746, 88, 2475, 8, 10, True, True),
    VideoMode(125, 5120, 2160, 50, "64:27", 742500, 6600, 1096, 88, 2250, 8, 10, True, True),
    VideoMode(126, 5120, 2160, 60, "64:27", 742500, 5500, 164, 88, 2250, 8, 10, True, True),
    VideoMode(127, 5120, 2160, 100, "64:27", 1485000, 6600, 1096, 88, 2250, 8, 10, True, True),
    VideoMode(193, 5120, 2160, 120, "64:27", 1485000, 5500, 164, 88, 2250, 8, 10, True, True),
    VideoMode(194, 7680, 4320, 24, "16:9", 1188000, 11000, 2552, 176, 4500, 16, 20, True, True),
    VideoMode(195, 7680, 4320, 25, "16:9", 1188000, 10800, 2352, 176, 4400, 16, 20, True, True),
    VideoMode(196, 7680, 4320, 30, "16:9", 1188000, 9000, 552, 176, 4400, 16, 20, True, True),
    VideoMode(197, 7680, 4320, 48, "16:9", 2376000, 11000, 2552, 176, 4500, 16, 20, True, True),
    VideoMode(198, 7680, 4320, 50, "16:9", 2376000, 10800, 2352, 176, 4400, 16, 20, True, True),
    VideoMode(199, 7680, 4320, 60, "16:9", 2376000, 9000, 552, 176, 4400, 16, 20, True, True),
    VideoMode(200, 7680, 4320, 100, "16:9", 4752000, 10560, 2112, 176, 4500, 16, 20, True, True),
    VideoMode(201, 7680, 4320, 120, "16:9", 4752000, 8800, 352, 176, 4500, 16, 20, True, True),
    VideoMode(202, 7680, 4320, 24, "64:27", 1188000, 11000, 2552, 176, 4500, 16, 20, True, True),
    VideoMode(203, 7680, 4320, 25, "64:27", 1188000, 10800, 2352, 176, 4400, 16, 20, True, True),
    VideoMode(204, 7680, 4320, 30, "64:27", 1188000, 9000, 552, 176, 4400, 16, 20, True, True),
    VideoMode(205, 7680, 4320, 48, "64:27", 2376000, 11000, 2552, 176, 4500, 16, 20, True, True),
    VideoMode(206, 7680, 4320, 50, "64:27", 2376000, 10800, 2352, 176, 4400, 16, 20, True, True),
    VideoMode(207, 7680, 4320, 60, "64:27", 2376000, 9000, 552, 176, 4400, 16, 20, True, True),
    VideoMode(208, 7680, 4320, 100, "64:27", 4752000, 10560, 2112, 176, 4500, 16, 20, True, True),
    VideoMode(209, 7680, 4320, 120, "64:27", 4752000, 8800, 352, 176, 4500, 16, 20, True, True),
    VideoMode(210, 10240, 4320, 24, "64:27", 1485000, 12500, 1492, 176, 4950, 16, 20, True, True),
    VideoMode(211, 10240, 4320, 25, "64:27", 1485000, 13500, 2492, 176, 4400, 16, 20, True, True),
    VideoMode(212, 10240, 4320, 30, "64:27", 1485000, 11000, 288, 176, 4500, 16, 20, True, True),
    VideoMode(213, 10240, 4320, 48, "64:27", 2970000, 12500, 1492, 176, 4950, 16, 20, True, True),
    VideoMode(214, 10240, 4320, 50, "64:27", 2970000, 13500, 2492, 176, 4400, 16, 20, True, True),
    VideoMode(215, 10240, 4320, 60, "64:27", 2970000, 11000, 288, 176, 4500, 16, 20, True, True),
    VideoMode(216, 10240, 4320, 100, "64:27", 5940000, 13200, 2192, 176, 4500, 16, 20, True, True),
    VideoMode(217, 10240, 4320, 120, "64:27", 5940000, 11000, 288, 176, 4500, 16, 20, True, True),
    VideoMode(218, 4096, 2160, 100, "256:135", 1188000, 5280, 800, 88, 2250, 8, 10, True, True),
    VideoMode(219, 4096, 2160, 120, "256:135", 1188000, 4400, 88, 88, 2250, 8, 10, True, True),
)


def cta_timing_variants(vic: int) -> tuple[VideoMode, ...]:
    """Return all vertical timings for one VIC at its listed clock, shortest porch first.

    CTA-861-I Table 1 notes k and w. A short video descriptor does not select
    a porch. Each alternative keeps the same nominal rate and sync widths.
    """
    base = CTA_MODES[vic]
    offsets: tuple[int, ...]
    if vic in (8, 9, 12, 13):
        offsets = (1,)
    elif vic in (23, 24, 27, 28):
        offsets = (1, 2)
    else:
        return (base,)
    return (base,) + tuple(
        replace(base, v_total=base.v_total + extra, v_front_porch=base.v_front_porch + extra)
        for extra in offsets
    )


def cta_avi_pr_codes(vic: int) -> tuple[int, ...]:
    """Return permitted AVI InfoFrame byte 5 PR codes under CTA-861-I Tables 15–16.

    Send each pixel PR + 1 times at the same wire width and clock. Multiple
    choices require AVI signalling, even for PR zero. EDID names the VIC only.
    """
    mode = CTA_MODES[vic]
    if 10 <= vic <= 13 or 25 <= vic <= 28:
        return tuple(range(10))
    if vic in (14, 15, 29, 30):
        return (0, 1)
    if 35 <= vic <= 38:
        return (0, 1, 3)
    return (mode.pixel_repetition - 1,)


DMT_MODES = _index(
    VideoMode(0x01, 640, 350, 85, "64:35", 31500, 832, 32, 64, 445, 32, 3, True, False),
    VideoMode(0x02, 640, 400, 85, "16:10", 31500, 832, 32, 64, 445, 1, 3, False, True),
    VideoMode(0x03, 720, 400, 85, "9:5", 35500, 936, 36, 72, 446, 1, 3, False, True),
    VideoMode(0x04, 640, 480, 60, "4:3", 25175, 800, 16, 96, 525, 10, 2, False, False),
    VideoMode(0x05, 640, 480, 72, "4:3", 31500, 832, 24, 40, 520, 9, 3, False, False),
    VideoMode(0x06, 640, 480, 75, "4:3", 31500, 840, 16, 64, 500, 1, 3, False, False),
    VideoMode(0x07, 640, 480, 85, "4:3", 36000, 832, 56, 56, 509, 1, 3, False, False),
    VideoMode(0x08, 800, 600, 56, "4:3", 36000, 1024, 24, 72, 625, 1, 2, True, True),
    VideoMode(0x09, 800, 600, 60, "4:3", 40000, 1056, 40, 128, 628, 1, 4, True, True),
    VideoMode(0x0A, 800, 600, 72, "4:3", 50000, 1040, 56, 120, 666, 37, 6, True, True),
    VideoMode(0x0B, 800, 600, 75, "4:3", 49500, 1056, 16, 80, 625, 1, 3, True, True),
    VideoMode(0x0C, 800, 600, 85, "4:3", 56250, 1048, 32, 64, 631, 1, 3, True, True),
    VideoMode(0x0D, 800, 600, 120, "4:3", 73250, 960, 48, 32, 636, 3, 4, True, False, reduced_blanking=True),
    VideoMode(0x0E, 848, 480, 60, "16:9", 33750, 1088, 16, 112, 517, 6, 8, True, True),
    VideoMode(0x0F, 1024, 768, 87, "4:3", 44900, 1264, 8, 176, 817, 0, 8, True, True, interlaced=True),
    VideoMode(0x10, 1024, 768, 60, "4:3", 65000, 1344, 24, 136, 806, 3, 6, False, False),
    VideoMode(0x11, 1024, 768, 70, "4:3", 75000, 1328, 24, 136, 806, 3, 6, False, False),
    VideoMode(0x12, 1024, 768, 75, "4:3", 78750, 1312, 16, 96, 800, 1, 3, True, True),
    VideoMode(0x13, 1024, 768, 85, "4:3", 94500, 1376, 48, 96, 808, 1, 3, True, True),
    VideoMode(0x14, 1024, 768, 120, "4:3", 115500, 1184, 48, 32, 813, 3, 4, True, False, reduced_blanking=True),
    VideoMode(0x15, 1152, 864, 75, "4:3", 108000, 1600, 64, 128, 900, 1, 3, True, True),
    VideoMode(0x16, 1280, 768, 60, "15:9", 68250, 1440, 48, 32, 790, 3, 7, True, False, reduced_blanking=True),
    VideoMode(0x17, 1280, 768, 60, "15:9", 79500, 1664, 64, 128, 798, 3, 7, False, True),
    VideoMode(0x18, 1280, 768, 75, "15:9", 102250, 1696, 80, 128, 805, 3, 7, False, True),
    VideoMode(0x19, 1280, 768, 85, "15:9", 117500, 1712, 80, 136, 809, 3, 7, False, True),
    VideoMode(0x1A, 1280, 768, 120, "15:9", 140250, 1440, 48, 32, 813, 3, 7, True, False, reduced_blanking=True),
    VideoMode(0x1B, 1280, 800, 60, "16:10", 71000, 1440, 48, 32, 823, 3, 6, True, False, reduced_blanking=True),
    VideoMode(0x1C, 1280, 800, 60, "16:10", 83500, 1680, 72, 128, 831, 3, 6, False, True),
    VideoMode(0x1D, 1280, 800, 75, "16:10", 106500, 1696, 80, 128, 838, 3, 6, False, True),
    VideoMode(0x1E, 1280, 800, 85, "16:10", 122500, 1712, 80, 136, 843, 3, 6, False, True),
    VideoMode(0x1F, 1280, 800, 120, "16:10", 146250, 1440, 48, 32, 847, 3, 6, True, False, reduced_blanking=True),
    VideoMode(0x20, 1280, 960, 60, "4:3", 108000, 1800, 96, 112, 1000, 1, 3, True, True),
    VideoMode(0x21, 1280, 960, 85, "4:3", 148500, 1728, 64, 160, 1011, 1, 3, True, True),
    VideoMode(0x22, 1280, 960, 120, "4:3", 175500, 1440, 48, 32, 1017, 3, 4, True, False, reduced_blanking=True),
    VideoMode(0x23, 1280, 1024, 60, "5:4", 108000, 1688, 48, 112, 1066, 1, 3, True, True),
    VideoMode(0x24, 1280, 1024, 75, "5:4", 135000, 1688, 16, 144, 1066, 1, 3, True, True),
    VideoMode(0x25, 1280, 1024, 85, "5:4", 157500, 1728, 64, 160, 1072, 1, 3, True, True),
    VideoMode(0x26, 1280, 1024, 120, "5:4", 187250, 1440, 48, 32, 1084, 3, 7, True, False, reduced_blanking=True),
    VideoMode(0x27, 1360, 768, 60, "16:9", 85500, 1792, 64, 112, 795, 3, 6, True, True),
    VideoMode(0x28, 1360, 768, 120, "16:9", 148250, 1520, 48, 32, 813, 3, 5, True, False, reduced_blanking=True),
    VideoMode(0x29, 1400, 1050, 60, "4:3", 101000, 1560, 48, 32, 1080, 3, 4, True, False, reduced_blanking=True),
    VideoMode(0x2A, 1400, 1050, 60, "4:3", 121750, 1864, 88, 144, 1089, 3, 4, False, True),
    VideoMode(0x2B, 1400, 1050, 75, "4:3", 156000, 1896, 104, 144, 1099, 3, 4, False, True),
    VideoMode(0x2C, 1400, 1050, 85, "4:3", 179500, 1912, 104, 152, 1105, 3, 4, False, True),
    VideoMode(0x2D, 1400, 1050, 120, "4:3", 208000, 1560, 48, 32, 1112, 3, 4, True, False, reduced_blanking=True),
    VideoMode(0x2E, 1440, 900, 60, "16:10", 88750, 1600, 48, 32, 926, 3, 6, True, False, reduced_blanking=True),
    VideoMode(0x2F, 1440, 900, 60, "16:10", 106500, 1904, 80, 152, 934, 3, 6, False, True),
    VideoMode(0x30, 1440, 900, 75, "16:10", 136750, 1936, 96, 152, 942, 3, 6, False, True),
    VideoMode(0x31, 1440, 900, 85, "16:10", 157000, 1952, 104, 152, 948, 3, 6, False, True),
    VideoMode(0x32, 1440, 900, 120, "16:10", 182750, 1600, 48, 32, 953, 3, 6, True, False, reduced_blanking=True),
    VideoMode(0x33, 1600, 1200, 60, "4:3", 162000, 2160, 64, 192, 1250, 1, 3, True, True),
    VideoMode(0x34, 1600, 1200, 65, "4:3", 175500, 2160, 64, 192, 1250, 1, 3, True, True),
    VideoMode(0x35, 1600, 1200, 70, "4:3", 189000, 2160, 64, 192, 1250, 1, 3, True, True),
    VideoMode(0x36, 1600, 1200, 75, "4:3", 202500, 2160, 64, 192, 1250, 1, 3, True, True),
    VideoMode(0x37, 1600, 1200, 85, "4:3", 229500, 2160, 64, 192, 1250, 1, 3, True, True),
    VideoMode(0x38, 1600, 1200, 120, "4:3", 268250, 1760, 48, 32, 1271, 3, 4, True, False, reduced_blanking=True),
    VideoMode(0x39, 1680, 1050, 60, "16:10", 119000, 1840, 48, 32, 1080, 3, 6, True, False, reduced_blanking=True),
    VideoMode(0x3A, 1680, 1050, 60, "16:10", 146250, 2240, 104, 176, 1089, 3, 6, False, True),
    VideoMode(0x3B, 1680, 1050, 75, "16:10", 187000, 2272, 120, 176, 1099, 3, 6, False, True),
    VideoMode(0x3C, 1680, 1050, 85, "16:10", 214750, 2288, 128, 176, 1105, 3, 6, False, True),
    VideoMode(0x3D, 1680, 1050, 120, "16:10", 245500, 1840, 48, 32, 1112, 3, 6, True, False, reduced_blanking=True),
    VideoMode(0x3E, 1792, 1344, 60, "4:3", 204750, 2448, 128, 200, 1394, 1, 3, False, True),
    VideoMode(0x3F, 1792, 1344, 75, "4:3", 261000, 2456, 96, 216, 1417, 1, 3, False, True),
    VideoMode(0x40, 1792, 1344, 120, "4:3", 333250, 1952, 48, 32, 1423, 3, 4, True, False, reduced_blanking=True),
    VideoMode(0x41, 1856, 1392, 60, "4:3", 218250, 2528, 96, 224, 1439, 1, 3, False, True),
    VideoMode(0x42, 1856, 1392, 75, "4:3", 288000, 2560, 128, 224, 1500, 1, 3, False, True),
    VideoMode(0x43, 1856, 1392, 120, "4:3", 356500, 2016, 48, 32, 1474, 3, 4, True, False, reduced_blanking=True),
    VideoMode(0x44, 1920, 1200, 60, "16:10", 154000, 2080, 48, 32, 1235, 3, 6, True, False, reduced_blanking=True),
    VideoMode(0x45, 1920, 1200, 60, "16:10", 193250, 2592, 136, 200, 1245, 3, 6, False, True),
    VideoMode(0x46, 1920, 1200, 75, "16:10", 245250, 2608, 136, 208, 1255, 3, 6, False, True),
    VideoMode(0x47, 1920, 1200, 85, "16:10", 281250, 2624, 144, 208, 1262, 3, 6, False, True),
    VideoMode(0x48, 1920, 1200, 120, "16:10", 317000, 2080, 48, 32, 1271, 3, 6, True, False, reduced_blanking=True),
    VideoMode(0x49, 1920, 1440, 60, "4:3", 234000, 2600, 128, 208, 1500, 1, 3, False, True),
    VideoMode(0x4A, 1920, 1440, 75, "4:3", 297000, 2640, 144, 224, 1500, 1, 3, False, True),
    VideoMode(0x4B, 1920, 1440, 120, "4:3", 380500, 2080, 48, 32, 1525, 3, 4, True, False, reduced_blanking=True),
    VideoMode(0x4C, 2560, 1600, 60, "16:10", 268500, 2720, 48, 32, 1646, 3, 6, True, False, reduced_blanking=True),
    VideoMode(0x4D, 2560, 1600, 60, "16:10", 348500, 3504, 192, 280, 1658, 3, 6, False, True),
    VideoMode(0x4E, 2560, 1600, 75, "16:10", 443250, 3536, 208, 280, 1672, 3, 6, False, True),
    VideoMode(0x4F, 2560, 1600, 85, "16:10", 505250, 3536, 208, 280, 1682, 3, 6, False, True),
    VideoMode(0x50, 2560, 1600, 120, "16:10", 552750, 2720, 48, 32, 1694, 3, 6, True, False, reduced_blanking=True),
    VideoMode(0x51, 1366, 768, 60, "16:9", 85500, 1792, 70, 143, 798, 3, 3, True, True),
    VideoMode(0x52, 1920, 1080, 60, "16:9", 148500, 2200, 88, 44, 1125, 4, 5, True, True),
    VideoMode(0x53, 1600, 900, 60, "16:9", 108000, 1800, 24, 80, 1000, 1, 3, True, True, reduced_blanking=True),
    VideoMode(0x54, 2048, 1152, 60, "16:9", 162000, 2250, 26, 80, 1200, 1, 3, True, True, reduced_blanking=True),
    VideoMode(0x55, 1280, 720, 60, "16:9", 74250, 1650, 110, 40, 750, 5, 5, True, True),
    VideoMode(0x56, 1366, 768, 60, "16:9", 72000, 1500, 14, 56, 800, 1, 3, True, True, reduced_blanking=True),
    VideoMode(0x57, 4096, 2160, 60, "256:135", 556744, 4176, 8, 32, 2222, 48, 8, True, False, reduced_blanking=True),
    VideoMode(0x58, 4096, 2160, 59.94, "256:135", 556188, 4176, 8, 32, 2222, 48, 8, True, False, reduced_blanking=True),
)


def _dmt_standard_codes() -> dict[int, bytes]:
    """VESA DMT 1.0 rev. 13 Table 2-1, pp. 10–12, Standard Timing column."""
    pairs = {}
    for mode in DMT_MODES.values():
        # 53h and 54h are the only reduced-blanking timings with a pair.
        if mode.reduced_blanking and mode.code not in (0x53, 0x54):
            continue
        if (mode.interlaced or not 60 <= mode.refresh_hz <= 123
                or mode.width % 8 or mode.width > 2288):
            continue
        for aspect, (x, y) in enumerate(((16, 10), (4, 3), (5, 4), (16, 9))):
            if mode.width * y == mode.height * x:
                pairs[mode.code] = bytes([mode.width // 8 - 31, (aspect << 6) | (int(mode.refresh_hz) - 60)])
                break
    return pairs


# Wire order is the Standard Timing byte pair, e.g. DMT 3Bh is B3 0F.
# A final 00 is significant (B3 00 is DMT 3Ah).
DMT_STANDARD_CODES = MappingProxyType(_dmt_standard_codes())
_DMT_STANDARD_IDS = {pair: code for code, pair in DMT_STANDARD_CODES.items()}


def dmt_id_from_standard(raw: bytes) -> int | None:
    """Return the DMT ID for an assigned VESA Standard Timing pair."""
    return _DMT_STANDARD_IDS.get(raw)


# Public tuple format used by the CTA parser and existing integrations.
VIC_TABLE: dict[int, tuple[int, int, float, bool]] = {
    code: (m.width, m.height, float(m.refresh_hz), m.interlaced) for code, m in CTA_MODES.items()
}


# E-EDID 1.4 established timings III, bytes 6..11 in MSB-first bit order.
ESTABLISHED_III = (
    1, 2, 3, 7, 14, 12, 19, 21, 22, 23, 24, 25, 32, 33, 35, 37,
    39, 46, 47, 48, 49, 41, 42, 43, 44, 57, 58, 59, 60, 51, 52, 53,
    54, 55, 62, 63, 65, 66, 68, 69, 70, 71, 73, 74,
)
