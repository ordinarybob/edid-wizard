"""Create or replace a full-frame resolution in a specific timing list."""

from __future__ import annotations

from collections.abc import Mapping

from ..parser import DetailedTiming, DisplayIdTiming, EdidData
from ..parser.base import _parse_detailed_timing
from ..timing import MarginTiming, TimingParams, _calculate_signal
from ._common import rebind
from .dtd import _location, _position, _timings, add_detailed_timing, set_detailed_timing


def _timing_source(
    edid: EdidData, target: str, extension_index: int | None,
    replace_index: int | None, record_index: int | None,
) -> tuple[EdidData, int, DetailedTiming | DisplayIdTiming | None]:
    """Select the same descriptor for calculation and encoding, including record-local indices."""
    if target != "displayid":
        if replace_index is None:
            return edid, 0, None
        rows = _timings(edid, _location(edid, target, extension_index))
        return edid, 0, _parse_detailed_timing(rows[_position(replace_index, len(rows))])
    if extension_index is not None:
        edid = edid.with_extension(extension_index)
        if edid.displayid_index != extension_index:
            raise ValueError("Choose a DisplayID extension")
    if not edid.displayid:
        raise ValueError("Add a DisplayID extension before adding a DisplayID resolution")
    kind = 1 if edid.displayid.version_major == 1 else 7
    if replace_index is None:
        return edid, kind, None
    timings = edid.displayid.timings
    if record_index is not None:
        timings = [t for t in timings if t.record_index == record_index]
    if type(replace_index) is not int or not 0 <= replace_index < len(timings):
        raise ValueError("DisplayID timing index out of range")
    previous = timings[replace_index]
    if previous.timing_type != kind:
        raise ValueError("Selected timing belongs to another DisplayID version")
    return edid, kind, previous


def _program_signal(
    kind: int, previous: DetailedTiming | DisplayIdTiming | None,
    width: int, height: int, refresh_hz: float | None, *, method: str,
    interlaced: bool, video_optimized: bool, manual: Mapping[str, object] | None,
    polarity: tuple[bool, bool] | None, clipboard: bool, cru_image_size: bool,
    h_rate_khz: float | None, pixel_clock_khz: int | None, margins: bool, separate_borders: bool,
    h_border: int | None, v_border: int | None,
) -> tuple[TimingParams, int | None, int | None]:
    if margins and not separate_borders:
        raise ValueError("Calculated margins require a base EDID 1.4 timing")
    if margins and (h_border is not None or v_border is not None):
        raise ValueError("Choose calculated margins or explicit borders, not both")
    # Both the calculator and the descriptor writer produce separate sync.
    composite = previous if isinstance(previous, DetailedTiming) and previous.sync_type != 3 else None
    if composite is not None and not cru_image_size:
        raise ValueError("Use explicit CRU conversion or keep composite sync in the raw editor")
    if polarity is None and method in ("exact", "exact-reduced") and previous is not None:
        if composite is not None:
            # CRU reads bits 1 and 2 as polarities even for sync on green and serration.
            h = composite.h_sync_positive
            polarity = (h if h is not None else not composite.sync_on_green), bool(composite.serrated)
        elif previous.h_sync_positive is not None and previous.v_sync_positive is not None:
            polarity = previous.h_sync_positive, previous.v_sync_positive
    timing = _calculate_signal(
        width, height, refresh_hz, method=method, interlaced=interlaced, dtd=kind == 0,
        clock_step_khz=1 if kind == 7 else 10, video_optimized=video_optimized,
        manual=manual, polarity=polarity, clipboard=clipboard,
        h_rate_khz=h_rate_khz, pixel_clock_khz=pixel_clock_khz, margins=margins,
    )
    if isinstance(timing, MarginTiming):
        h_border = timing.h_margin
        v_border = timing.v_margin // (2 if interlaced else 1)
    elif kind == 0 and (method == "cvt-rb2" or separate_borders and method in ("gtf", "cvt", "cvt-rb")):
        # CVT 1.2 Errata E2 §3.4.3 item 3 rules out margins in every RB2 timing.
        if method == "cvt-rb2" and (h_border or v_border):
            raise ValueError("CVT-RB2 requires zero borders. Use Manual to specify borders.")
        # Inheriting an old border would change the requested rate and calculated totals.
        h_border = 0 if h_border is None else h_border
        v_border = 0 if v_border is None else v_border
    return timing, h_border, v_border


def _check_cru_size(target: str, enabled: bool, width_mm: int | None, height_mm: int | None) -> None:
    if type(enabled) is not bool:
        raise ValueError("cru_image_size must be a boolean")
    if enabled and (target == "displayid" or width_mm is not None or height_mm is not None):
        raise ValueError("cru_image_size requires an EDID timing without explicit image dimensions")


def program_timing(
    edid: EdidData, width: int, height: int, refresh_hz: float | None = None,
    *, method: str = "cvt-rb2", target: str = "base", interlaced: bool = False,
    extension_index: int | None = None, position: int | None = None, replace_index: int | None = None,
    video_optimized: bool = False, manual: Mapping[str, object] | None = None,
    h_rate_khz: float | None = None, pixel_clock_khz: int | None = None, margins: bool = False,
    polarity: tuple[bool, bool] | None = None,
    h_image_size_mm: int | None = None, v_image_size_mm: int | None = None, cru_image_size: bool = False,
    preferred: bool | None = None, ycbcr420: bool | None = None,
    h_border: int | None = None, v_border: int | None = None,
    stereo_mode: int | None = None, stereo: int | None = None, aspect_code: int | None = None,
    record_index: int | None = None, create: bool = False, cru_type_i: bool = False,
) -> EdidData:
    """Use full-frame pixels, field refresh and an explicit destination.

    A replacement occupies the exact original slot, including in a full list.
    Calculations use the final format's actual pixel clock increment.
    Direct GTF also accepts a line rate or fixed clock. GTF, CVT and CVT-RB
    margins replace both borders and require an EDID 1.4 base descriptor.
    Direct CVT-RB2 clears inherited borders and requires zero border values.
    Exact and Exact reduced retain the replaced timing's separate sync
    polarities unless an explicit pair is supplied. EDID stereo_mode and
    DisplayID stereo use separate encodings. Omission preserves existing flags.
    CRU mode uses the encoded active counts, including field height, to set
    image size. Only that mode converts a composite descriptor to separate sync.
    """
    _check_cru_size(target, cru_image_size, h_image_size_mm, v_image_size_mm)
    if replace_index is not None and position is not None:
        raise ValueError("Choose insert position or replace index, never both")
    displayid = target == "displayid"
    if target not in ("base", "cta", "vtb", "displayid"):
        raise ValueError(f"Unknown timing target {target!r}")
    if type(create) is not bool:
        raise ValueError("create must be a boolean")
    if type(cru_type_i) is not bool:
        raise ValueError("cru_type_i must be a boolean")
    if cru_type_i and not create:
        raise ValueError("CRU revision 1 requires a new Type I list")
    if not displayid and (record_index is not None or create):
        raise ValueError("A timing record requires a DisplayID target")
    if create and replace_index is not None:
        raise ValueError("Cannot replace an existing timing in a new list")
    before = edid
    if displayid:
        if h_border is not None or v_border is not None or stereo_mode is not None:
            raise ValueError("EDID borders and stereo mode do not apply to DisplayID timings")
        if h_image_size_mm is not None or v_image_size_mm is not None:
            raise ValueError("DisplayID Type I/VII timings carry no physical image size")
    elif aspect_code is not None:
        raise ValueError("An explicit aspect code requires a DisplayID timing")
    elif stereo is not None:
        raise ValueError("Use stereo_mode for EDID detailed timings")
    elif preferred is not None or ycbcr420 is not None:
        raise ValueError("Use the native list order for an EDID detailed timing")
    edid, kind, previous = _timing_source(edid, target, extension_index, replace_index, record_index)
    timing, h_border, v_border = _program_signal(
        kind, previous, width, height, refresh_hz, method=method, interlaced=interlaced,
        video_optimized=video_optimized, manual=manual, polarity=polarity, clipboard=False,
        cru_image_size=cru_image_size, h_rate_khz=h_rate_khz, pixel_clock_khz=pixel_clock_khz,
        margins=margins, separate_borders=target == "base" and edid.base.raw[18:20] == b"\x01\x04",
        h_border=h_border, v_border=v_border,
    )
    if displayid:
        from ..signals import displayid_aspect_code
        from .displayid import add_displayid_timing, set_displayid_timing

        # The picture aspect can differ from the sample grid. A replacement
        # on the same grid keeps its aspect unless the caller specifies one.
        grid = timing.h_active, timing.v_active
        if aspect_code is None and (previous is None or (previous.h_active, previous.v_active) != grid):
            aspect_code = displayid_aspect_code(*grid)
        if replace_index is not None:
            result = set_displayid_timing(
                edid, replace_index, **timing.as_displayid(kind), preferred=preferred, ycbcr420=ycbcr420,
                stereo=stereo, aspect_code=aspect_code, record_index=record_index,
            )
        else:
            assert aspect_code is not None
            result = add_displayid_timing(
                edid, **timing.as_displayid(kind), timing_type=kind, index=position,
                preferred=False if preferred is None else preferred,
                ycbcr420=False if ycbcr420 is None else ycbcr420, stereo=0 if stereo is None else stereo,
                aspect_code=aspect_code, record_index=record_index, create=create, cru_type_i=cru_type_i,
            )
        return rebind(before, result) if extension_index is not None else result
    # The two border arguments are passed separately, including on replacement.
    fields = TimingParams.as_dtd(timing)
    if cru_image_size:
        h_image_size_mm = fields["h_active"] // 4
        v_image_size_mm = fields["v_active"] // 4
    if replace_index is not None:
        return set_detailed_timing(
            edid, replace_index, **fields, sync_type=3, target=target, extension_index=extension_index,
            h_image_size_mm=h_image_size_mm, v_image_size_mm=v_image_size_mm,
            h_border=h_border, v_border=v_border, stereo_mode=stereo_mode,
        )
    return add_detailed_timing(
        edid, **fields, position=position, target=target, extension_index=extension_index,
        h_image_size_mm=h_image_size_mm, v_image_size_mm=v_image_size_mm,
        h_border=0 if h_border is None else h_border, v_border=0 if v_border is None else v_border,
        stereo_mode=0 if stereo_mode is None else stereo_mode,
    )
