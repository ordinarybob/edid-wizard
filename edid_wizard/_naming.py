"""DRM connector naming: canonical regex + validation helpers."""
import re

# Anchored, length-bounded — defeats catastrophic backtracking.
# Uses `\Z` (absolute end-of-string) rather than `$` so that a trailing
# `\n` cannot slip past validation (Python's default-mode `$` matches the
# position immediately before a final newline). See R-S25-NARROW-DISC
# Wave C.5: a trailing `\n` would otherwise be interpolated into the
# kernel cmdline by persist.get_firmware_kernel_param and silently
# corrupt the bootloader config.
_CONNECTOR_RE = re.compile(
    r"\Acard(0|[1-9]\d{0,6})-([A-Za-z][A-Za-z-]{1,15})-([1-9]\d{0,9})\Z", re.ASCII
)


_CONNECTOR_HINT = (
    "(expected format like 'card0-HDMI-A-1' or 'card1-HDMI-A-1'; "
    "run 'edid-wizard list' to see connectors)"
)


def validate_connector(connector: str) -> None:
    """Raise ValueError if connector is not a valid DRM connector name."""
    if not isinstance(connector, str):
        raise ValueError(f"connector must be str, got {type(connector).__name__}")
    if len(connector) > 64:
        raise ValueError(f"connector name too long: {len(connector)} chars (max 64)")
    # Defensive whitespace guard: even though the anchored regex below
    # (with \A...\Z) already rejects whitespace, an explicit check makes
    # the contract loud and gives a clearer error message for the most
    # dangerous shape (a trailing `\n` that would otherwise interpolate
    # into a kernel cmdline).
    if any(c.isspace() for c in connector):
        raise ValueError(
            f"Invalid connector name: {connector!r} (contains whitespace) {_CONNECTOR_HINT}"
        )
    # drm_drv.c allocates extended minors starting at 192. drm_connector.c
    # names each connector with a positive IDA index of type signed int.
    match = _CONNECTOR_RE.match(connector)
    if not match or int(match[1]) >= 1 << 20 or int(match[3]) >= 1 << 31:
        raise ValueError(f"Invalid connector name: {connector!r} {_CONNECTOR_HINT}")


def extract_card_number(connector: str) -> str:
    """Return the card number from a validated connector name."""
    validate_connector(connector)
    m = _CONNECTOR_RE.match(connector)
    assert m is not None
    return m.group(1)


def extract_connector_suffix(connector: str) -> str:
    """Return the suffix (e.g. 'HDMI-A-1') from a validated connector name."""
    validate_connector(connector)
    m = _CONNECTOR_RE.match(connector)
    assert m is not None
    return f"{m.group(2)}-{m.group(3)}"
