"""Paired-marker block primitives shared by config-rewriting backends.

W1-C consolidation: Dracut/UpdateGrub/Mkinitcpio/Booster all manage a
BEGIN..END marked region inside a foreign config file. The three
operations — assert the markers are well-paired, extract the body the
backend cares about, splice a new body into place — were copy-pasted
across `_bootloader_backends` and `_initramfs_backends` with subtly
divergent state machines. This module pins the canonical shape so
every call site shares one tested implementation.

R-S25-NARROW-DISC B.3 invariant preserved literally: `assert_paired_
markers` refuses to operate when BEGIN..END pairing is malformed
(missing END, duplicated BEGIN, END-before-BEGIN). The downstream
rewrite state machines only clear `in_block` on END, so a missing END
would silently drop every config line from BEGIN through EOF —
boot-breaking data loss on the next initramfs / grub regen.
"""

from __future__ import annotations

from collections.abc import Callable

__all__ = [
    "assert_paired_markers",
    "extract_managed",
    "rewrite_block",
]


def assert_paired_markers(
    text: str,
    *,
    begin: str,
    end: str,
    context: str,
    exc_factory: Callable[[str], BaseException] = ValueError,
) -> None:
    """Raise via `exc_factory` if BEGIN..END markers in `text` are unpaired.

    R-S25-NARROW-DISC B.3: refuse to rewrite a config when the managed-
    block markers are unpaired. The marked-block state machines in
    `rewrite_block` flip `in_block=True` on BEGIN and only clear it on
    a matching END; an unpaired BEGIN would silently drop every line
    from BEGIN through EOF on rewrite — boot-breaking data loss.

    Spec: BEGIN and END must each appear at most once, must appear the
    same number of times, and if both are present BEGIN must precede
    END. Nested blocks are unsupported. Zero pairs is fine — the first
    registration; `rewrite_block` will synthesise a fresh pair at EOF.

    `exc_factory` defaults to `ValueError` so the primitive has no
    dependency on the persistence error hierarchy; backend call sites
    pass `InitramfsRegenerateError` / `BootloaderInvocationError` to
    preserve their existing error-type contract.
    """
    lines = text.splitlines()
    begin_count = sum(1 for line in lines if line.strip() == begin)
    end_count = sum(1 for line in lines if line.strip() == end)
    if begin_count == 0 and end_count == 0:
        return
    if begin_count != end_count:
        raise exc_factory(
            f"{context}: malformed managed block — "
            f"{begin_count} BEGIN marker(s) and {end_count} END marker(s) "
            f"found. The block must be paired BEGIN..END or absent. "
            f"Inspect the file and restore the missing marker, or remove "
            f"the unpaired marker, before retrying."
        )
    if begin_count > 1:
        raise exc_factory(
            f"{context}: malformed managed block — "
            f"found {begin_count} BEGIN markers. Nested or duplicated "
            f"managed blocks are not supported. Inspect the file and "
            f"collapse to a single paired BEGIN..END block before retrying."
        )
    begin_idx = next(i for i, line in enumerate(lines) if line.strip() == begin)
    end_idx = next(i for i, line in enumerate(lines) if line.strip() == end)
    if end_idx < begin_idx:
        raise exc_factory(
            f"{context}: malformed managed block — END marker precedes "
            f"BEGIN marker. Inspect the file and restore the correct "
            f"BEGIN..END ordering before retrying."
        )


def extract_managed(
    text: str,
    *,
    begin: str,
    end: str,
    parser: Callable[[str], list[str]],
) -> list[str]:
    """Walk the BEGIN..END block in `text` and return parser(body) results.

    `parser` is invoked once per line inside the block (between BEGIN
    and END exclusive) and returns the managed items extracted from
    that line (empty list if the line carries no managed payload). The
    callable form preserves per-backend body shape — `FILES+=(...)`,
    `extra_files: a,b,c`, `GRUB_CMDLINE_LINUX_DEFAULT="..."` — without
    leaking shape concerns into this primitive.

    Caller must invoke `assert_paired_markers` before this function to
    surface unpaired-marker corruption; this primitive trusts the
    invariant and silently tolerates a missing END (treats remainder
    of file as in-block) — same loop shape as the legacy state
    machines.
    """
    out: list[str] = []
    in_block = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == begin:
            in_block = True
            continue
        if stripped == end:
            in_block = False
            continue
        if in_block:
            out.extend(parser(line))
    return out


def rewrite_block(
    text: str,
    *,
    begin: str,
    end: str,
    body: str,
) -> str:
    """Replace only the owned lines. An absent, empty block is a no-op."""
    assert_paired_markers(text, begin=begin, end=end, context="boot configuration")
    lines = text.splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if line.strip() == begin), None)
    stop = next((i for i, line in enumerate(lines) if line.strip() == end), None)
    if not body:
        if start is None or stop is None:
            return text
        if stop == len(lines) - 1 and not text.endswith("\n") and start:
            # An appended block inherits the source's missing final newline.
            lines[start - 1] = lines[start - 1].removesuffix("\n").removesuffix("\r")
        return "".join(lines[:start] + lines[stop + 1 :])
    newline = "\r\n" if "\r\n" in text else "\n"
    block = newline.join([begin, *body.splitlines(), end])
    if start is None or stop is None:
        separator = newline if text and not text.endswith("\n") else ""
        return text + separator + block + ("" if separator else newline)
    if lines[stop].endswith("\n"):
        block += newline
    return "".join(lines[:start]) + block + "".join(lines[stop + 1 :])
