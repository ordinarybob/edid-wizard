"""Create or replace a full-frame resolution in a specific timing list."""

from __future__ import annotations

from collections.abc import Mapping

from ..parser import EdidData
from ..parser.base import _parse_detailed_timing
from ..timing import calculate_timing
from ._common import rebind
from .dtd import _location, _position, _timings, add_detailed_timing, set_detailed_timing


def program_timing(
    edid: EdidData, width: int, height: int, refresh_hz: float | None = None,
    *, method: str = "cvt-rb2", target: str = "base", interlaced: bool = False,
    extension_index: int | None = None, position: int | None = None, replace_index: int | None = None,
    video_optimized: bool = False, manual: Mapping[str, object] | None = None,
    polarity: tuple[bool, bool] | None = None,
    h_image_size_mm: int | None = None, v_image_size_mm: int | None = None,
    preferred: bool | None = None, ycbcr420: bool | None = None,
    h_border: int | None = None, v_border: int | None = None,
    stereo_mode: int | None = None, stereo: int | None = None, aspect_code: int | None = None,
    record_index: int | None = None, create: bool = False,
) -> EdidData:
    """Use full-frame pixels, field refresh and an explicit destination.

    A replacement occupies the exact original slot, including in a full list.
    Calculations use the final format's actual pixel clock increment.
    Exact and Exact reduced retain the replaced timing's separate sync
    polarities unless an explicit pair is supplied. EDID stereo_mode and
    DisplayID stereo use separate encodings. Omission preserves existing flags.
    """
    if replace_index is not None and position is not None:
        raise ValueError("Choose insert position or replace index, never both")
    displayid = target == "displayid"
    if target not in ("base", "cta", "vtb", "displayid"):
        raise ValueError(f"Unknown timing target {target!r}")
    if type(create) is not bool:
        raise ValueError("create must be a boolean")
    if not displayid and (record_index is not None or create):
        raise ValueError("A timing record requires a DisplayID target")
    if create and replace_index is not None:
        raise ValueError("Cannot replace an existing timing in a new list")
    kind = 0
    before = edid
    previous = None
    if displayid:
        if h_border is not None or v_border is not None or stereo_mode is not None:
            raise ValueError("EDID borders and stereo mode do not apply to DisplayID timings")
        if h_image_size_mm is not None or v_image_size_mm is not None:
            raise ValueError("DisplayID Type I/VII timings carry no physical image size")
        if extension_index is not None:
            edid = edid.with_extension(extension_index)
            if edid.displayid_index != extension_index:
                raise ValueError("Choose a DisplayID extension")
        if not edid.displayid:
            raise ValueError("Add a DisplayID extension before adding a DisplayID resolution")
        kind = 1 if edid.displayid.version_major == 1 else 7
        timings = edid.displayid.timings
        if record_index is not None:
            timings = [t for t in timings if t.record_index == record_index]
        if type(replace_index) is int and 0 <= replace_index < len(timings):
            previous = timings[replace_index]
            if previous.timing_type != kind:
                raise ValueError("Selected timing belongs to another DisplayID version")
    elif aspect_code is not None:
        raise ValueError("An explicit aspect code requires a DisplayID timing")
    elif stereo is not None:
        raise ValueError("Use stereo_mode for EDID detailed timings")
    elif preferred is not None or ycbcr420 is not None:
        raise ValueError("Use the native list order for an EDID detailed timing")
    if polarity is None and method in ("exact", "exact-reduced") and replace_index is not None:
        if previous is not None:
            polarity = previous.h_sync_positive, previous.v_sync_positive
        elif not displayid:
            rows = _timings(edid, _location(edid, target, extension_index))
            original = _parse_detailed_timing(rows[_position(replace_index, len(rows))])
            if original.h_sync_positive is not None and original.v_sync_positive is not None:
                polarity = original.h_sync_positive, original.v_sync_positive
    timing = calculate_timing(
        width, height, refresh_hz, method=method, interlaced=interlaced, dtd=not displayid,
        clock_step_khz=10 if kind == 1 else 1, video_optimized=video_optimized,
        manual=manual, polarity=polarity,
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
                preferred=preferred or False, ycbcr420=ycbcr420 or False, stereo=0 if stereo is None else stereo,
                aspect_code=aspect_code, record_index=record_index, create=create,
            )
        return rebind(before, result) if extension_index is not None else result
    if replace_index is not None:
        return set_detailed_timing(
            edid, replace_index, **timing.as_dtd(), sync_type=3, target=target, extension_index=extension_index,
            h_image_size_mm=h_image_size_mm, v_image_size_mm=v_image_size_mm,
            h_border=h_border, v_border=v_border, stereo_mode=stereo_mode,
        )
    return add_detailed_timing(
        edid, **timing.as_dtd(), position=position, target=target, extension_index=extension_index,
        h_image_size_mm=h_image_size_mm, v_image_size_mm=v_image_size_mm,
        h_border=0 if h_border is None else h_border, v_border=0 if v_border is None else v_border,
        stereo_mode=0 if stereo_mode is None else stereo_mode,
    )
