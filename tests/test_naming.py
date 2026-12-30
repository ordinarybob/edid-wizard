"""Regression tests for edid_wizard._naming — connector name validation.

R-S25-NARROW-DISC Wave C.5 audit finding:
  function: _CONNECTOR_RE / validate_connector
  file:     edid_wizard/_naming.py
  antipattern: tag_dispatch_missing_terminator

The audit identified three concrete bug surfaces collapsed under one
module-level finding (line_range 5-17). Each TestClass below pins the
LITERAL minimal_repro_sketch from the audit, not a synthesized
simplification, per the project's "regression checks pin the historical
bug shape" rule.

  1. TestConnectorReAnchorRegression
       LITERAL repro: `validate_connector('card0-HDMI-A-1\\n')` was
       accepted because Python's default-mode `$` matches the position
       immediately before a final `\\n`. Fix: `\\Z` (absolute
       end-of-string) anchors.

  2. TestConnectorWhitespaceGuard
       Per the audit remediation: "Add a regression test for trailing
       '\\n', '\\r', tab, and embedded space." These shapes must all
       reject — the `\\Z` anchor alone catches the trailing `\\n`, but
       the explicit whitespace guard makes the contract loud and gives
       a clearer error message.

  3. TestConnectorInterpolationSafety
       The audit identifies the dangerous downstream consequence: the
       un-stripped connector string is interpolated by
       persist.get_firmware_kernel_param into a kernel cmdline token,
       which corrupts the bootloader config. This class asserts the
       whole-pipeline invariant: validate_connector + downstream
       interpolation never produces a string containing whitespace.
"""

import pytest

from edid_wizard._naming import (
    _CONNECTOR_RE,
    extract_card_number,
    extract_connector_suffix,
    validate_connector,
)

# ---------------------------------------------------------------------------
# Finding 1 of 3: regex anchor regression (`$` -> `\Z`)
# ---------------------------------------------------------------------------


class TestConnectorReAnchorRegression:
    """Pin the LITERAL audit repro: trailing `\\n` must not slip through.

    Audit minimal_repro_sketch:
        validate_connector('card0-HDMI-A-1\\n') — passes. Then persist
        code: connector + '.bin' becomes 'card0-HDMI-A-1\\n.bin'; the
        f-string above ends up writing
        'drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1\\n.bin' into
        the bootloader cmdline file.
    """

    def test_trailing_newline_literal_repro(self):
        # LITERAL repro from audit minimal_repro_sketch.
        with pytest.raises(ValueError, match="Invalid connector name"):
            validate_connector("card0-HDMI-A-1\n")

    def test_trailing_newline_regex_does_not_match(self):
        """Direct regex-level check: `\\A...\\Z` (not `$`) must be used."""
        # `$` in default mode would have returned a Match here; `\Z` does not.
        assert _CONNECTOR_RE.match("card0-HDMI-A-1\n") is None

    def test_canonical_name_still_accepted(self):
        """Sanity: the anchor fix did not break the happy path."""
        validate_connector("card0-HDMI-A-1")  # must not raise
        assert _CONNECTOR_RE.match("card0-HDMI-A-1") is not None

    def test_extractors_also_reject_trailing_newline(self):
        """extract_* delegate to validate_connector — same protection."""
        with pytest.raises(ValueError, match="Invalid connector name"):
            extract_card_number("card0-HDMI-A-1\n")
        with pytest.raises(ValueError, match="Invalid connector name"):
            extract_connector_suffix("card0-HDMI-A-1\n")


# ---------------------------------------------------------------------------
# Finding 2 of 3: whitespace guard for the full audit-enumerated set
# ---------------------------------------------------------------------------


class TestConnectorWhitespaceGuard:
    """Audit remediation, verbatim:

        "Add a regression test for trailing '\\n', '\\r', tab, and
         embedded space."

    Each member of that set must reject with the same ValueError.
    """

    # The four shapes the audit explicitly enumerates, plus the
    # combined-shape (`\r\n`) and the embedded-newline mid-name shape
    # which the audit identified as already-rejected (we pin those too
    # so a future regression in the anchor/guard logic is caught).
    AUDIT_WHITESPACE_SHAPES = [
        "card0-HDMI-A-1\n",   # trailing LF — the primary bug
        "card0-HDMI-A-1\r",   # trailing CR — audit remediation list
        "card0-HDMI-A-1\t",   # trailing tab — audit remediation list
        "card0-HDMI-A-1 ",    # trailing space — audit remediation list
        "card0-HDMI-A-1\r\n", # trailing CRLF — combined shape
        "card0-HDMI-A-\n1",   # embedded LF mid-suffix
    ]

    @pytest.mark.parametrize("name", AUDIT_WHITESPACE_SHAPES)
    def test_whitespace_shapes_rejected(self, name):
        with pytest.raises(ValueError, match="Invalid connector name"):
            validate_connector(name)

    def test_trailing_newline_error_mentions_whitespace(self):
        """The defensive guard yields a more informative error message
        for the most dangerous shape (trailing newline). This is the
        audit remediation's explicit whitespace-guard branch — not the
        generic regex-mismatch branch.
        """
        with pytest.raises(ValueError, match="whitespace"):
            validate_connector("card0-HDMI-A-1\n")


# ---------------------------------------------------------------------------
# Finding 3 of 3: downstream interpolation safety invariant
# ---------------------------------------------------------------------------


class TestConnectorInterpolationSafety:
    """The audit's why_dangerous traces the bug to its downstream
    consequence:

        "the caller in persist.py:829 builds the kernel cmdline with
         the ORIGINAL un-stripped connector string ... The resulting
         cmdline carries an embedded newline into the bootloader
         config and silently breaks the kernel boot line."

    This class asserts the whole-pipeline invariant the audit calls
    for: any name that passes validate_connector is safe to interpolate
    into a kernel cmdline f-string without introducing whitespace.
    """

    DANGEROUS_INPUTS = [
        "card0-HDMI-A-1\n",
        "card0-HDMI-A-1\r",
        "card0-HDMI-A-1\t",
        "card0-HDMI-A-1 ",
    ]

    @pytest.mark.parametrize("dangerous", DANGEROUS_INPUTS)
    def test_dangerous_input_never_reaches_interpolation(self, dangerous):
        """For each dangerous shape, validate_connector must reject
        BEFORE any caller could interpolate it. The downstream
        f-string in persist.get_firmware_kernel_param is therefore
        unreachable with a whitespace-bearing connector.
        """
        with pytest.raises(ValueError):
            validate_connector(dangerous)

    @pytest.mark.parametrize("dangerous", DANGEROUS_INPUTS)
    def test_extractors_reject_before_returning(self, dangerous):
        """Extractors are the doorway to interpolation
        (extract_connector_suffix is used by persist to build
        `drm.edid_firmware=<suffix>:edid/<connector>.bin`). They must
        reject too — never returning a substring derived from a
        whitespace-bearing input.
        """
        with pytest.raises(ValueError):
            extract_connector_suffix(dangerous)
        with pytest.raises(ValueError):
            extract_card_number(dangerous)

    def test_canonical_name_safe_to_interpolate(self):
        """Positive control: the canonical name yields a clean cmdline
        token with no embedded whitespace. This pins the post-fix
        invariant the audit's why_dangerous calls for.
        """
        name = "card0-HDMI-A-1"
        validate_connector(name)  # must not raise
        suffix = extract_connector_suffix(name)
        # Build the exact f-string from the audit's why_dangerous text.
        cmdline_token = f"drm.edid_firmware={suffix}:edid/{name}.bin"
        # No whitespace anywhere in the interpolated token.
        assert not any(c.isspace() for c in cmdline_token)
        assert cmdline_token == (
            "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin"
        )


@pytest.mark.parametrize("name", ("card192-DP-1", "card1048575-DVI-D-1000", "card0-SPI-2147483647"))
def test_extended_drm_card_and_connector_numbers(name):
    validate_connector(name)
    assert f"card{extract_card_number(name)}-{extract_connector_suffix(name)}" == name


@pytest.mark.parametrize("name", (
    "card1048576-DP-1", "card0-DP-2147483648", "card0-DP-0", "card01-DP-1", "card0-DP-01",
))
def test_reject_unrepresentable_and_noncanonical_connector_numbers(name):
    with pytest.raises(ValueError, match="Invalid connector name"):
        validate_connector(name)


def test_extended_card_selector_conflict(tmp_path, monkeypatch):
    from edid_wizard import persist, system
    from edid_wizard.persist.firmware import check_firmware_selector

    for port in ("card0-DP-1", "card192-DP-10"):
        (tmp_path / port).mkdir()
    ports = system.list_drm_connectors(drm_base=str(tmp_path))
    assert ports == ["card0-DP-1", "card192-DP-10"]
    monkeypatch.setattr(persist, "list_drm_connectors", lambda: ports)
    with pytest.raises(ValueError, match="card192-DP-10"):
        check_firmware_selector("card0-DP-1")
    check_firmware_selector("card192-DP-10")


@pytest.mark.parametrize("bad", ("HDMI-A-1", "card0-HDMI-A-1\n"))
def test_invalid_connector_errors_include_examples_and_list_hint(bad):
    with pytest.raises(ValueError) as exc_info:
        validate_connector(bad)
    message = str(exc_info.value)
    assert "card0-HDMI-A-1" in message
    assert "card1-HDMI-A-1" in message
    assert "edid-wizard list" in message
