"""Create or replace a full-frame resolution in a specific timing list."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .._capabilities import check_displayid_timing, timing_ranges
from ..layout import cta_descriptors, cta_records, cta_start, displayid_records
from ..parser import DetailedTiming, DisplayIdTiming, EdidData
from ..parser.base import _parse_detailed_timing
from ..parser.displayid import displayid_version_issue
from ..signals import Signal
from ..timing import TIMING_METHODS, MarginTiming, TimingParams, _calculate_signal
from ..validation import _check_declared_range, _fits_link, _link_ceiling_summary, checked_display_range, link_limits
from ._common import format_block_label, format_choices, rebind
from ._descriptors import base_slots, is_padding, is_timing
from .blocks import add_extension
from .dtd import _location, _position, _timings, add_detailed_timing, set_detailed_timing

_VALID_TARGETS = ("auto", "base", "cta", "vtb", "displayid")
_EXPLICIT_TARGETS = ("base", "cta", "vtb", "displayid")


@dataclass(frozen=True, slots=True)
class PlannedTiming:
    edid: EdidData
    target: str
    extension_index: int | None
    kind: int
    method: str
    previous: DetailedTiming | DisplayIdTiming | None
    timing: TimingParams
    h_border: int | None
    v_border: int | None
    created_displayid: bool = False
    constraint_issues: tuple[str, ...] = ()
    auto_notes: tuple[str, ...] = ()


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
    did_blocks = [e.index for e in edid.extensions if e.tag == 0x70 and not e.error]
    if extension_index is not None:
        edid = edid.with_extension(extension_index)
        if edid.displayid_index != extension_index:
            avail = format_choices(did_blocks) or "none"
            raise ValueError(
                f"Extension {extension_index} is not a DisplayID extension "
                f"(available DisplayID extensions: {avail})."
            )
    if not edid.displayid:
        raise ValueError(
            "No DisplayID extension is present in this EDID. "
            "Add a DisplayID 2.0 extension (Extensions -> Add DisplayID 2.0) or choose automatic target selection."
        )
    kind = 1 if edid.displayid.version_major == 1 else 7
    if replace_index is None:
        return edid, kind, None
    timings = edid.displayid.timings
    if record_index is not None:
        timings = [t for t in timings if t.record_index == record_index]
    if type(replace_index) is not int or not 0 <= replace_index < len(timings):
        bounds = f"0–{len(timings) - 1}" if timings else "none"
        scope = f" in record {record_index}" if record_index is not None else ""
        raise ValueError(
            f"DisplayID timing index out of range (got {replace_index}{scope}; "
            f"found {len(timings)} timing(s); valid indices: {bounds})."
        )
    previous = timings[replace_index]
    if previous.timing_type != kind:
        prev_type = "VII" if previous.timing_type == 7 else "I"
        want_type = "VII" if kind == 7 else "I"
        raise ValueError(
            f"Selected timing uses DisplayID Type {prev_type} from another DisplayID version, which does not match "
            f"{format_block_label(edid.displayid_index or 0, 0x70)} "
            f"(DisplayID {edid.displayid.version_major}.x requires Type {want_type})."
        )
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
        raise ValueError("Calculated 1.8% overscan margins require a base EDID 1.4 timing (target='base').")
    if margins and (h_border is not None or v_border is not None):
        raise ValueError("Choose either calculated margins or explicit borders, not both.")
    # Both the calculator and the descriptor writer produce separate sync.
    composite = previous if isinstance(previous, DetailedTiming) and previous.sync_type != 3 else None
    if composite is not None and not cru_image_size:
        raise ValueError(
            "This timing uses composite sync. Enable CRU image size conversion to convert it to separate sync, "
            "or keep composite sync in the raw descriptor editor."
        )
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
            raise ValueError(
                "CVT-RB2 requires zero borders under CVT 1.2 Errata E2. "
                "Clear both border values or use Manual mode to specify borders."
            )
        # Inheriting an old border would change the requested rate and calculated totals.
        h_border = 0 if h_border is None else h_border
        v_border = 0 if v_border is None else v_border
    return timing, h_border, v_border


def _check_cru_size(target: str, enabled: bool, width_mm: int | None, height_mm: int | None) -> None:
    if type(enabled) is not bool:
        raise ValueError("cru_image_size must be a boolean ('CRU image size' option).")
    if enabled and (target == "displayid" or width_mm is not None or height_mm is not None):
        raise ValueError(
            "cru_image_size (CRU image size conversion) requires an EDID detailed timing (base, cta, or vtb) "
            "without explicit image width or height in mm."
        )


def _timing_to_signal(
    t: TimingParams, target: str, kind: int, separate_borders: bool,
    previous: DetailedTiming | DisplayIdTiming | None, h_border: int | None, v_border: int | None,
) -> Signal:
    hb = 0
    vb = 0
    if kind == 0 and separate_borders:
        hb = getattr(previous, "h_border", 0) if h_border is None else h_border
        vb = getattr(previous, "v_border", 0) if v_border is None else v_border
    ht = t.h_total + 2 * hb
    vt = t.v_total + (4 if t.interlaced else 2) * vb
    hz = t.pixel_clock_khz * (2000 if t.interlaced else 1000) / (ht * vt) if ht and vt else t.refresh_rate
    return Signal(
        t.h_active, t.v_active, hz, t.interlaced, t.pixel_clock_khz, ht, vt, None,
        (t.h_front_porch, t.h_sync_width, t.v_front_porch, t.v_sync_width,
         int(t.h_sync_positive), int(t.v_sync_positive)),
    )


def _check_timing_constraints(
    edid: EdidData, t: TimingParams, target: str, kind: int, *,
    separate_borders: bool, previous: DetailedTiming | DisplayIdTiming | None,
    h_border: int | None, v_border: int | None, ycbcr420: bool | None,
) -> tuple[str, ...]:
    sig = _timing_to_signal(t, target, kind, separate_borders, previous, h_border, v_border)
    issues: list[str] = []
    try:
        limits = checked_display_range(edid)
    except ValueError as exc:
        issues.append(str(exc))
    else:
        if limits is not None:
            try:
                _check_declared_range(sig, limits, set(), edid.base.edid_revision)
            except ValueError as exc:
                issues.append(str(exc))
    spans = timing_ranges(edid)
    if spans:
        try:
            check_displayid_timing(sig, spans, added=True)
        except ValueError as exc:
            issues.append(str(exc))
    link = link_limits(edid)
    # DisplayID Type VII ycbcr420=True is optional 4:2:0 alongside full-rate RGB.
    if (link.hdmi or link.forum_present) and not _fits_link(sig, link, frozenset(), only_420=False):
        ceiling = _link_ceiling_summary(sig, link, False)
        issues.append(
            f"Timing {sig.label} ({float(sig.pixel_clock_khz) / 1000:.3f} MHz) exceeds the HDMI link budget "
            f"({ceiling})."
        )
    return tuple(issues)


def _candidate_methods(
    kind: int, *, interlaced: bool, manual: Mapping[str, object] | None,
    h_rate_khz: float | None, pixel_clock_khz: int | None, margins: bool, video_optimized: bool,
) -> tuple[str, ...]:
    if manual is not None:
        return ("manual",)
    if h_rate_khz is not None or pixel_clock_khz is not None:
        return ("gtf",)
    if video_optimized:
        return ("cvt-rb2",)
    if margins:
        return ("cvt", "gtf") if interlaced else ("cvt-rb", "cvt", "gtf")
    if interlaced:
        return ("cvt", "gtf")
    if kind == 7:
        return ("cvt-rb2", "cvt-rb3", "cvt-rb", "cvt", "gtf")
    return ("cvt-rb2", "cvt-rb", "cvt", "gtf")


def _base_has_free_slot(edid: EdidData) -> bool:
    slots = base_slots(edid.base.raw)
    occupied = sum(1 for row in slots if is_timing(row) or not is_padding(row))
    return occupied < 4


def _cta_has_room_for_dtd(raw: bytes) -> bool:
    try:
        descs = cta_descriptors(raw)
        if raw[1] == 3:
            return sum(len(r.wire) for r in cta_records(raw)) + 18 * (len(descs) + 1) <= 123
        if raw[1] in (1, 2):
            return cta_start(raw) + 18 * (len(descs) + 1) <= 127
    except ValueError:
        return False
    return False


def _displayid_has_room_for_timing(raw: bytes, *, preferred: bool | None, ycbcr420: bool | None) -> bool:
    if displayid_version_issue(raw[1]):
        return False
    v2 = (raw[1] >> 4) == 2
    if ycbcr420 and not v2:
        return False
    tag = 0x22 if v2 else 3
    try:
        records = displayid_records(raw)
    except ValueError:
        return False
    want_pref = bool(preferred)
    want_420 = bool(ycbcr420)
    last_match = next(
        (r for r in reversed(records) if r.tag == tag and not (r.revision or 0) & 0x70),
        None,
    )
    can_append = False
    if last_match is not None:
        rev = (last_match.revision or 0) & 7
        if not (want_pref and rev >= 2 or want_420 and rev < 2):
            can_append = True
    needed = 20 if can_append else 23
    return sum(len(r.wire) for r in records) + needed <= 121


def _plan_in_target(
    edid: EdidData, target: str, extension_index: int | None,
    width: int, height: int, refresh_hz: float | None, *, method: str,
    interlaced: bool, replace_index: int | None, video_optimized: bool,
    manual: Mapping[str, object] | None, h_rate_khz: float | None, pixel_clock_khz: int | None,
    margins: bool, polarity: tuple[bool, bool] | None, cru_image_size: bool,
    preferred: bool | None, ycbcr420: bool | None,
    h_border: int | None, v_border: int | None, record_index: int | None,
    clipboard: bool, created_displayid: bool = False, extra_notes: tuple[str, ...] = (),
) -> PlannedTiming:
    selected_edid, kind, previous = _timing_source(edid, target, extension_index, replace_index, record_index)
    separate = target == "base" and selected_edid.base.raw[18:20] == b"\x01\x04"
    if method != "auto":
        timing, hb, vb = _program_signal(
            kind, previous, width, height, refresh_hz, method=method, interlaced=interlaced,
            video_optimized=video_optimized, manual=manual, polarity=polarity, clipboard=clipboard,
            cru_image_size=cru_image_size, h_rate_khz=h_rate_khz, pixel_clock_khz=pixel_clock_khz,
            margins=margins, separate_borders=separate, h_border=h_border, v_border=v_border,
        )
        issues = _check_timing_constraints(
            selected_edid, timing, target, kind, separate_borders=separate,
            previous=previous, h_border=hb, v_border=vb, ycbcr420=ycbcr420,
        )
        return PlannedTiming(
            selected_edid, target, selected_edid.displayid_index if target == "displayid" else extension_index,
            kind, method, previous, timing, hb, vb,
            created_displayid=created_displayid, constraint_issues=issues, auto_notes=extra_notes,
        )

    candidates = _candidate_methods(
        kind, interlaced=interlaced, manual=manual, h_rate_khz=h_rate_khz,
        pixel_clock_khz=pixel_clock_khz, margins=margins, video_optimized=video_optimized,
    )
    skipped: list[str] = []
    errors: list[str] = []
    fallback: PlannedTiming | None = None
    resolved_ext = selected_edid.displayid_index if target == "displayid" else extension_index
    for cand in candidates:
        try:
            timing, hb, vb = _program_signal(
                kind, previous, width, height, refresh_hz, method=cand, interlaced=interlaced,
                video_optimized=video_optimized, manual=manual, polarity=polarity, clipboard=clipboard,
                cru_image_size=cru_image_size, h_rate_khz=h_rate_khz, pixel_clock_khz=pixel_clock_khz,
                margins=margins, separate_borders=separate, h_border=h_border, v_border=v_border,
            )
        except ValueError as exc:
            errors.append(f"{cand}: {exc}")
            continue
        issues = _check_timing_constraints(
            selected_edid, timing, target, kind, separate_borders=separate,
            previous=previous, h_border=hb, v_border=vb, ycbcr420=ycbcr420,
        )
        note = f"Auto-selected {TIMING_METHODS[cand]} ({cand})"
        if skipped:
            note += f" after skipping {format_choices(skipped)}"
        plan = PlannedTiming(
            selected_edid, target, resolved_ext, kind, cand, previous, timing, hb, vb,
            created_displayid=created_displayid, constraint_issues=issues,
            auto_notes=(*extra_notes, note),
        )
        if not issues:
            return plan
        skipped.append(f"{cand} ({issues[0]})")
        if fallback is None:
            fallback = plan
    if fallback is not None:
        return fallback
    raise ValueError(
        f"No automatic timing formula fits {format_block_label(resolved_ext or 0)}: "
        + "; ".join(errors)
    )


def _auto_candidates(
    edid: EdidData, *, displayid_only: bool, edid_only: bool, require_rb3: bool,
    preferred: bool | None, ycbcr420: bool | None,
) -> tuple[list[tuple[str, int | None]], list[str]]:
    options: list[tuple[str, int | None]] = []
    notes: list[str] = []
    if not displayid_only and not require_rb3:
        if _base_has_free_slot(edid):
            options.append(("base", None))
        else:
            notes.append("Skipped Base EDID (all 4 descriptor slots are occupied)")
        for ext in edid.extensions:
            if ext.tag != 2 or ext.error:
                continue
            if _cta_has_room_for_dtd(ext.raw):
                options.append(("cta", ext.index))
            else:
                notes.append(f"Skipped {format_block_label(ext.index, ext.tag)} (no room for an 18-byte DTD)")
    if not edid_only:
        did_exts = [e for e in edid.extensions if e.tag == 0x70 and not e.error]
        for major in (2, 1):
            if major == 1 and (require_rb3 or ycbcr420):
                continue
            for ext in did_exts:
                if (ext.raw[1] >> 4) != major:
                    continue
                if _displayid_has_room_for_timing(ext.raw, preferred=preferred, ycbcr420=ycbcr420):
                    options.append(("displayid", ext.index))
                else:
                    notes.append(
                        f"Skipped {format_block_label(ext.index, ext.tag)} "
                        f"(insufficient space for a Type {'VII' if major == 2 else 'I'} timing)"
                    )
    return options, notes


def plan_timing(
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
    clipboard: bool = False,
) -> PlannedTiming:
    """Validate inputs, optionally auto-select target/method, and return a timing plan."""
    _check_cru_size(target, cru_image_size, h_image_size_mm, v_image_size_mm)
    if target not in _VALID_TARGETS:
        raise ValueError(
            f"Unknown timing target {target!r}. Valid targets: {format_choices(_VALID_TARGETS)}."
        )
    if method != "auto" and (not isinstance(method, str) or method not in TIMING_METHODS):
        raise ValueError(
            f"Unknown timing method {method!r}. Valid methods: auto, {format_choices(TIMING_METHODS)}."
        )
    if replace_index is not None and position is not None:
        raise ValueError("Choose either an insert position or a replacement index, not both.")
    if type(create) is not bool:
        raise ValueError("Starting a new DisplayID timing list must be a boolean.")
    if type(cru_type_i) is not bool:
        raise ValueError("cru_type_i must be a boolean ('CRU Type I revision 1' option).")
    if cru_type_i and not create:
        raise ValueError("CRU Type I revision 1 applies only when creating a new Type I DisplayID timing list.")
    if create and replace_index is not None:
        raise ValueError(
            "Cannot replace an existing timing while creating a new DisplayID timing list. "
            "Clear the replacement index or disable creating a new list."
        )
    if create and record_index is not None:
        raise ValueError(
            "Cannot create a new DisplayID timing list while targeting an existing record (record_index). "
            "Clear record_index or set create=False."
        )
    if target != "displayid" and (record_index is not None or create):
        raise ValueError(
            "Selecting or creating a DisplayID timing list requires a DisplayID target (target='displayid'). "
            "Set target to 'displayid' or clear those options."
        )
    has_did_fields = any(v is not None for v in (aspect_code, stereo, preferred, ycbcr420))
    has_edid_fields = (
        any(v is not None for v in (h_border, v_border, stereo_mode, h_image_size_mm, v_image_size_mm))
        or cru_image_size
    )
    if target == "displayid":
        if h_border is not None or v_border is not None or stereo_mode is not None:
            raise ValueError(
                "EDID borders and EDID stereo mode do not apply to DisplayID timings. "
                "Clear those fields or choose base, cta, or vtb."
            )
        if h_image_size_mm is not None or v_image_size_mm is not None:
            raise ValueError(
                "DisplayID Type I/VII timings carry no physical image size. "
                "Clear the image dimensions in mm or choose an EDID target (base, cta, or vtb)."
            )
    elif target != "auto":
        if aspect_code is not None:
            raise ValueError("An explicit aspect code requires a DisplayID timing (target='displayid').")
        if stereo is not None:
            raise ValueError(
                "DisplayID stereo encoding does not apply to EDID detailed timings. "
                "Use the EDID stereo mode setting instead."
            )
        if preferred is not None:
            raise ValueError(
                "EDID detailed timings do not have a separate preferred flag. "
                "Move the timing to the first slot (native list order) to make it preferred."
            )
        if ycbcr420 is not None:
            raise ValueError(
                "EDID detailed timings cannot carry a YCbCr 4:2:0-only flag. "
                "Use DisplayID 2.x Type VII revision 2+ or CTA 4:2:0 video data blocks instead."
            )
    else:
        if replace_index is not None or position is not None or extension_index is not None:
            raise ValueError(
                "Automatic target selection applies only to new insertions without a fixed block or slot. "
                f"Choose an explicit target ({format_choices(_EXPLICIT_TARGETS)}) when replacing or placing at a slot."
            )
        if has_did_fields and has_edid_fields:
            raise ValueError(
                "Cannot combine DisplayID-only options (preferred, YCbCr 4:2:0, stereo, aspect code) "
                "with EDID-only options (borders, image size, EDID stereo mode)."
            )
        if margins and has_did_fields:
            raise ValueError(
                "Calculated 1.8% overscan margins require an EDID 1.4 Base EDID timing "
                "and cannot be combined with DisplayID-only options."
            )

    if target != "auto":
        return _plan_in_target(
            edid, target, extension_index, width, height, refresh_hz, method=method,
            interlaced=interlaced, replace_index=replace_index, video_optimized=video_optimized,
            manual=manual, h_rate_khz=h_rate_khz, pixel_clock_khz=pixel_clock_khz,
            margins=margins, polarity=polarity, cru_image_size=cru_image_size,
            preferred=preferred, ycbcr420=ycbcr420, h_border=h_border, v_border=v_border,
            record_index=record_index, clipboard=clipboard,
        )

    require_rb3 = method == "cvt-rb3"
    candidates, notes = _auto_candidates(
        edid, displayid_only=has_did_fields, edid_only=has_edid_fields or margins,
        require_rb3=require_rb3, preferred=preferred, ycbcr420=ycbcr420,
    )
    fallback: PlannedTiming | None = None
    for cand_target, cand_ext in candidates:
        try:
            plan = _plan_in_target(
                edid, cand_target, cand_ext, width, height, refresh_hz, method=method,
                interlaced=interlaced, replace_index=None, video_optimized=video_optimized,
                manual=manual, h_rate_khz=h_rate_khz, pixel_clock_khz=pixel_clock_khz,
                margins=margins, polarity=polarity, cru_image_size=cru_image_size,
                preferred=preferred, ycbcr420=ycbcr420, h_border=h_border, v_border=v_border,
                record_index=None, clipboard=clipboard, extra_notes=tuple(notes),
            )
        except ValueError as exc:
            notes.append(f"Skipped {format_block_label(cand_ext or 0)} ({exc})")
            continue
        if not plan.constraint_issues:
            return plan
        if fallback is None:
            fallback = plan
    if fallback is not None:
        return fallback
    if not (has_edid_fields or margins) and len(edid.extensions) < 254:
        try:
            extended = add_extension(edid, "displayid-2")
        except ValueError as exc:
            notes.append(f"Could not add a DisplayID 2.0 extension ({exc})")
        else:
            new_idx = extended.displayid_index
            notes.append(
                f"Added a new DisplayID 2.0 extension ({format_block_label(new_idx or 0, 0x70)}) "
                "because no existing timing block had room or supported this timing"
            )
            return _plan_in_target(
                extended, "displayid", new_idx, width, height, refresh_hz, method=method,
                interlaced=interlaced, replace_index=None, video_optimized=video_optimized,
                manual=manual, h_rate_khz=h_rate_khz, pixel_clock_khz=pixel_clock_khz,
                margins=margins, polarity=polarity, cru_image_size=cru_image_size,
                preferred=preferred, ycbcr420=ycbcr420, h_border=h_border, v_border=v_border,
                record_index=None, clipboard=clipboard, created_displayid=True, extra_notes=tuple(notes),
            )
    raise ValueError(
        "Could not place this timing automatically in any EDID timing block. "
        + ("; ".join(notes) if notes else "No compatible timing container is available.")
    )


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
    """Use full-frame pixels, field refresh and a destination ('auto', 'base', 'cta', 'vtb', or 'displayid').

    A replacement occupies the exact original slot, including in a full list.
    Calculations use the final format's actual pixel clock increment.
    Direct GTF also accepts a line rate or fixed clock. GTF, CVT and CVT-RB
    margins replace both borders and require an EDID 1.4 base descriptor.
    Direct CVT-RB2 clears inherited borders and requires zero border values.
    Exact and Exact reduced retain the replaced timing's separate sync
    polarities unless an explicit pair is supplied. EDID stereo mode and
    DisplayID stereo use separate encodings. Omission preserves existing flags.
    CRU mode uses the encoded active counts, including field height, to set
    image size. Only that mode converts a composite descriptor to separate sync.
    """
    before = edid
    plan = plan_timing(
        edid, width, height, refresh_hz, method=method, target=target, interlaced=interlaced,
        extension_index=extension_index, position=position, replace_index=replace_index,
        video_optimized=video_optimized, manual=manual, h_rate_khz=h_rate_khz,
        pixel_clock_khz=pixel_clock_khz, margins=margins, polarity=polarity,
        h_image_size_mm=h_image_size_mm, v_image_size_mm=v_image_size_mm, cru_image_size=cru_image_size,
        preferred=preferred, ycbcr420=ycbcr420, h_border=h_border, v_border=v_border,
        stereo_mode=stereo_mode, stereo=stereo, aspect_code=aspect_code,
        record_index=record_index, create=create, cru_type_i=cru_type_i, clipboard=False,
    )
    if plan.target == "displayid":
        from ..signals import displayid_aspect_code
        from .displayid import add_displayid_timing, set_displayid_timing

        # The picture aspect can differ from the sample grid. A replacement
        # on the same grid keeps its aspect unless the caller specifies one.
        grid = plan.timing.h_active, plan.timing.v_active
        if aspect_code is None and (
            plan.previous is None or (plan.previous.h_active, plan.previous.v_active) != grid
        ):
            aspect_code = displayid_aspect_code(*grid)
        if replace_index is not None:
            result = set_displayid_timing(
                plan.edid, replace_index, **plan.timing.as_displayid(plan.kind), preferred=preferred,
                ycbcr420=ycbcr420, stereo=stereo, aspect_code=aspect_code, record_index=record_index,
            )
        else:
            assert aspect_code is not None
            result = add_displayid_timing(
                plan.edid, **plan.timing.as_displayid(plan.kind), timing_type=plan.kind, index=position,
                preferred=False if preferred is None else preferred,
                ycbcr420=False if ycbcr420 is None else ycbcr420, stereo=0 if stereo is None else stereo,
                aspect_code=aspect_code, record_index=record_index, create=create, cru_type_i=cru_type_i,
            )
        return rebind(before, result) if extension_index is not None else result
    # The two border arguments are passed separately, including on replacement.
    fields = TimingParams.as_dtd(plan.timing)
    if cru_image_size:
        h_image_size_mm = fields["h_active"] // 4
        v_image_size_mm = fields["v_active"] // 4
    if replace_index is not None:
        return set_detailed_timing(
            plan.edid, replace_index, **fields, sync_type=3, target=plan.target,
            extension_index=plan.extension_index, h_image_size_mm=h_image_size_mm,
            v_image_size_mm=v_image_size_mm, h_border=plan.h_border, v_border=plan.v_border,
            stereo_mode=stereo_mode,
        )
    return add_detailed_timing(
        plan.edid, **fields, position=position, target=plan.target, extension_index=plan.extension_index,
        h_image_size_mm=h_image_size_mm, v_image_size_mm=v_image_size_mm,
        h_border=0 if plan.h_border is None else plan.h_border,
        v_border=0 if plan.v_border is None else plan.v_border,
        stereo_mode=0 if stereo_mode is None else stereo_mode,
    )
