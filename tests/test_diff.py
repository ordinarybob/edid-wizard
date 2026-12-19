"""Tests for edid_wizard.diff — shared EdidData diff helpers (T4.F).

The module unifies three previously-duplicated bodies of diff logic:

* CLI text diff (``edid-wizard diff <a> <b>``)
* Web /api/diff dict / list comparison
* Web /api/diff byte-level comparison

Each helper is exercised in isolation here; integration paths are
covered by ``tests/test_cli.py`` and ``tests/test_web.py``.
"""

from __future__ import annotations

from edid_wizard import diff as diff_mod
from edid_wizard import modifier
from edid_wizard.parser import BaseBlock, EdidData
from edid_wizard.parser.models import (
    DisplayIdBlock,
    DisplayIdProductIdentity,
)

# ---------------------------------------------------------------------------
# diff_edid_fields_text — CLI human-readable diff
# ---------------------------------------------------------------------------


class TestDiffEdidFieldsText:
    def test_identical_edids_produce_empty_diff(self, lg_g4):
        assert diff_mod.diff_edid_fields_text(lg_g4, lg_g4) == []

    def test_mutated_field_appears_in_diff(self, lg_g4):
        mutated = modifier.set_manufacturer_id(lg_g4, "ZZZ")
        lines = diff_mod.diff_edid_fields_text(lg_g4, mutated)
        # The manufacturer ID line must appear among the diffs.
        assert any("Manufacturer ID" in line and "ZZZ" in line for line in lines)

    def test_diff_lines_have_arrow_format(self, lg_g4):
        mutated = modifier.set_manufacturer_id(lg_g4, "ZZZ")
        lines = diff_mod.diff_edid_fields_text(lg_g4, mutated)
        assert all(" -> " in line for line in lines)


# ---------------------------------------------------------------------------
# diff_dicts — recursive dict comparison
# ---------------------------------------------------------------------------


class TestDiffDicts:
    def test_identical_dicts_return_empty(self):
        d = {"a": 1, "b": "hello"}
        assert diff_mod.diff_dicts(d, d) == []

    def test_changed_scalar(self):
        result = diff_mod.diff_dicts({"a": 1}, {"a": 2})
        assert result == [{"field": "a", "original": 1, "modified": 2}]

    def test_nested_path_uses_dot_notation(self):
        result = diff_mod.diff_dicts({"outer": {"inner": 1}}, {"outer": {"inner": 2}})
        assert len(result) == 1
        assert result[0]["field"] == "outer.inner"

    def test_added_key_in_modified_shows_as_diff(self):
        result = diff_mod.diff_dicts({}, {"new": 5})
        assert result == [{"field": "new", "original": None, "modified": 5}]

    def test_removed_key_shows_as_diff(self):
        result = diff_mod.diff_dicts({"gone": 7}, {})
        assert result == [{"field": "gone", "original": 7, "modified": None}]

    def test_root_scalar_difference_uses_root_label(self):
        # Non-dict, non-list args fall through to the scalar branch.
        result = diff_mod.diff_dicts(1, 2)
        assert result == [{"field": "(root)", "original": 1, "modified": 2}]


# ---------------------------------------------------------------------------
# diff_dict_lists — element-wise list comparison
# ---------------------------------------------------------------------------


class TestDiffDictLists:
    def test_identical_lists_return_empty(self):
        assert diff_mod.diff_dict_lists([1, 2, 3], [1, 2, 3], "items") == []

    def test_changed_element_shows_with_index_suffix(self):
        result = diff_mod.diff_dict_lists([1, 2], [1, 9], "items")
        assert result == [{"field": "items[1]", "original": 2, "modified": 9}]

    def test_extra_element_in_modified(self):
        result = diff_mod.diff_dict_lists([1], [1, 2], "items")
        assert result == [{"field": "items[1]", "original": None, "modified": 2}]

    def test_missing_element_in_modified(self):
        result = diff_mod.diff_dict_lists([1, 2], [1], "items")
        assert result == [{"field": "items[1]", "original": 2, "modified": None}]

    def test_dict_elements_recurse(self):
        result = diff_mod.diff_dict_lists(
            [{"x": 1}], [{"x": 2}], "items"
        )
        # Recursion into diff_dicts produces dotted path with index then key.
        assert result == [{"field": "items[0].x", "original": 1, "modified": 2}]


# ---------------------------------------------------------------------------
# diff_bytes — byte-level comparison
# ---------------------------------------------------------------------------


class TestDiffBytes:
    def test_identical_blobs_return_empty(self):
        assert diff_mod.diff_bytes(b"\x00\x01\x02", b"\x00\x01\x02") == []

    def test_single_byte_change_recorded(self):
        result = diff_mod.diff_bytes(b"\x00\x01\x02", b"\x00\xff\x02")
        assert result == [
            {"offset": "0x0001", "original": "0x01", "modified": "0xFF"},
        ]

    def test_length_mismatch_tail_bytes_reported(self):
        # Post-R-S25-NARROW-DISC C.4: tail bytes of the longer blob
        # MUST be reported as distinguishable (None on the missing side)
        # records, alongside a leading length_mismatch summary, so the
        # web /api/diff endpoint cannot silently understate a 128-byte
        # extension removal.
        result = diff_mod.diff_bytes(b"\x00", b"\x00\x01\x02")
        assert result == [
            {"offset": "length_mismatch", "original": "1 bytes", "modified": "3 bytes"},
            {"offset": "0x0001", "original": None, "modified": "0x01"},
            {"offset": "0x0002", "original": None, "modified": "0x02"},
        ]

    def test_offsets_are_hex_zero_padded_four_digits(self):
        a = bytes([0x00] * 257)
        b = bytearray(a)
        b[256] = 0xAA
        result = diff_mod.diff_bytes(bytes(a), bytes(b))
        assert result == [
            {"offset": "0x0100", "original": "0x00", "modified": "0xAA"},
        ]


# ---------------------------------------------------------------------------
# KILL5.F: post-S20 diff.py survivors
# ---------------------------------------------------------------------------


class TestKill5FFieldsToOrderedDictDropsHeaders:
    """Survivor: diff.py L38 ``if value != ""`` (NotEq_GtE mutation).

    Original: keeps only entries with non-empty value, dropping section
    headers like ``("— Base Block —", "")``.

    Mutated to ``>=``: every string is ``>= ""``, so headers are kept,
    inflating the dict and corrupting the diff output downstream.

    Pin the exact behaviour: header rows are excluded; non-header rows
    are preserved including any rows whose value happens to be a
    lexically small string.
    """

    def test_header_rows_excluded(self):
        pairs = [
            ("real-key", "hello"),
            ("— Section Header —", ""),
            ("another-key", "world"),
        ]
        result = diff_mod._fields_to_ordered_dict(pairs)
        assert result == {"real-key": "hello", "another-key": "world"}
        assert "— Section Header —" not in result

    def test_all_headers_yields_empty_dict(self):
        # If the filter degrades to `>=` instead of `!=`, this empty
        # dict assertion fails because every header has value == "".
        pairs = [("— A —", ""), ("— B —", ""), ("— C —", "")]
        assert diff_mod._fields_to_ordered_dict(pairs) == {}

    def test_non_empty_values_preserved_even_for_small_strings(self):
        # A space string " " is > "" and != "" -- both branches accept.
        # Same for "0". Post-R-S25-NARROW-DISC C.4: the discriminator
        # is now the dash-bracket SHAPE of the label, NOT emptiness of
        # the value, so a legitimate field labelled ``"header"`` (no
        # bracket dashes) with an empty value is preserved — only rows
        # whose label matches ``"— ... —"`` are filtered.
        pairs = [("k1", " "), ("k2", "0"), ("k3", "a"), ("header", "")]
        result = diff_mod._fields_to_ordered_dict(pairs)
        assert result == {"k1": " ", "k2": "0", "k3": "a", "header": ""}


class TestKill5FDiffDictListsBothDictsEquivalent:
    """EQUIVALENT mutation documentation.

    Survivor: diff.py L128
        ``if isinstance(orig[i], dict) and isinstance(modified[i], dict)``
        And_Or mutation.

    With `and`: recurse via diff_dicts only when both elements are dicts;
    otherwise append a single (orig, modified) record.

    With `or`: recurse via diff_dicts when EITHER element is a dict.
    BUT — inside ``diff_dicts(orig, modified)`` the very first line is
    ``if isinstance(orig, dict) and isinstance(modified, dict)`` (a
    separate, unmutated check at L86); when only one is a dict, that
    inner check fails, falls through to the ``elif orig != modified``
    branch (L103), and appends exactly one record with ``field = path``.
    The original ``else`` arm of L128 also appends one record with the
    same ``child_path``.  Net result: identical list of diff records.

    Verified across mixed cases (dict vs scalar, dict vs None, dict vs
    list) — same length, same payload.  Pin the behaviour so it remains
    observable.
    """

    def test_dict_vs_scalar_one_record_either_way(self):
        # If the mutation ever became visible this would diverge.
        result = diff_mod.diff_dict_lists([{"a": 1}], [42], "items")
        assert len(result) == 1
        assert result[0]["field"] == "items[0]"
        assert result[0]["original"] == {"a": 1}
        assert result[0]["modified"] == 42

    def test_dict_vs_none_one_record(self):
        result = diff_mod.diff_dict_lists([{"a": 1}], [None], "items")
        assert len(result) == 1
        assert result[0] == {
            "field": "items[0]", "original": {"a": 1}, "modified": None,
        }

    def test_dict_vs_dict_recurses(self):
        # Both dicts -> recurse regardless of `and` vs `or`.
        result = diff_mod.diff_dict_lists(
            [{"a": 1}], [{"a": 9}], "items"
        )
        assert result == [{"field": "items[0].a", "original": 1, "modified": 9}]


# ---------------------------------------------------------------------------
# R-S25-NARROW-DISC Wave C.3: empty-string-field vs section-header
# discriminator — literal audit minimal repro.
# ---------------------------------------------------------------------------


def _make_edid_with_monitor_name(name: str | None) -> EdidData:
    """Build a synthetic EDID with a specific monitor_name value.

    Mirrors the audit minimal repro: a Monitor Name descriptor whose
    13 ASCII payload bytes are all 0x20 padding parses to
    ``monitor_name = ""`` (parser/base.py:185 strips trailing spaces).
    A peer EDID with no Monitor Name descriptor has
    ``monitor_name = None``, and format_base_block omits the row.
    Pre-fix _fields_to_ordered_dict drops the empty-string row, then
    diff_edid_fields_text reports zero changes — the real difference is
    silently invisible.
    """
    base = BaseBlock(
        raw=b"\x00" * 128,
        manufacturer_id="TST",
        model_code=0,
        serial_number=0,
        edid_version=1,
        edid_revision=4,
        extension_count=0,
        checksum=0,
        monitor_name=name,
    )
    return EdidData(
        raw=b"\x00" * 128, base=base, cta=None,
        extra_blocks=[], parse_warnings=[],
    )


class TestFieldsToOrderedDictPreservesEmptyStringField:
    """R-S25-NARROW-DISC C.3 literal repro: blank Monitor Name vs absent.

    Pre-fix: ``_fields_to_ordered_dict`` filtered rows by
    ``value != ""``, conflating the empty-string sentinel used by
    section headers with legitimately empty Monitor Name fields. A
    real Monitor Name field whose 13 payload bytes were all 0x20
    padding (e.g. firmware-supplied EDID) parsed to ``monitor_name =
    ""`` and was silently dropped from the diff. Comparing it against
    a peer EDID with no Monitor Name descriptor returned an empty diff
    — the user-visible CLI ``edid-wizard diff <file1> <file2>``
    reported ZERO changes for a real, observable difference.
    """

    def test_blank_monitor_name_vs_absent_reports_a_change(self):
        # Audit literal repro: edid1.monitor_name = "" (all-spaces
        # descriptor payload), edid2.monitor_name = None (no descriptor).
        edid1 = _make_edid_with_monitor_name("")
        edid2 = _make_edid_with_monitor_name(None)
        lines = diff_mod.diff_edid_fields_text(edid1, edid2)
        # Pre-fix: this list was [] — zero reported changes.
        # Post-fix: the Monitor Name row survives the flatten step, and
        # the absent-side reads "(absent)".
        assert any("Monitor Name" in line for line in lines), (
            f"Monitor Name change must be reported; got: {lines}"
        )

    def test_blank_monitor_name_vs_named_reports_a_change(self):
        edid1 = _make_edid_with_monitor_name("")
        edid2 = _make_edid_with_monitor_name("FOO")
        lines = diff_mod.diff_edid_fields_text(edid1, edid2)
        assert any(
            "Monitor Name" in line and "FOO" in line for line in lines
        ), f"Monitor Name FOO must appear; got: {lines}"


def _make_edid_with_displayid_model(model_string: str) -> EdidData:
    """Build a synthetic EDID with a DisplayID product identity model."""
    base = BaseBlock(
        raw=b"\x00" * 128,
        manufacturer_id="TST",
        model_code=0,
        serial_number=0,
        edid_version=1,
        edid_revision=4,
        extension_count=1,
        checksum=0,
    )
    did = DisplayIdBlock(
        version_major=2,
        version_minor=0,
        length=0,
        product_type=0,
        extension_count=0,
        data_blocks=[],
        timings=[],
        raw=b"\x00" * 128,
        product_identity=DisplayIdProductIdentity(
            manufacturer="TST",
            product_code=0,
            serial_number=0,
            model_year=0,
            model_string=model_string,
        ),
    )
    return EdidData(
        raw=b"\x00" * 256, base=base, cta=None, displayid=did,
        extra_blocks=[], parse_warnings=[],
    )


class TestFieldsToOrderedDictPreservesEmptyStringDidModel:
    """R-S25-NARROW-DISC C.3 literal repro variant: empty DisplayID model.

    Pre-fix: DisplayID product identity with ``model_string = ""``
    (parser/displayid.py:177 yields this when ``raw_model`` is all
    0x00 or all spaces). format.py:316 unconditionally emits
    ``("DID Model", "")``, which the buggy
    ``_fields_to_ordered_dict`` filter then drops. The diff against a
    peer with a populated DID Model reported zero DID Model changes.
    """

    def test_empty_did_model_vs_named_reports_a_change(self):
        edid1 = _make_edid_with_displayid_model("")
        edid2 = _make_edid_with_displayid_model("UltraGear")
        lines = diff_mod.diff_edid_fields_text(edid1, edid2)
        assert any(
            "DID Model" in line and "UltraGear" in line for line in lines
        ), f"DID Model UltraGear must appear; got: {lines}"


# ---------------------------------------------------------------------------
# R-S25-NARROW-DISC Wave C.4: length-mismatch reporting in diff_bytes.
# ---------------------------------------------------------------------------


def _make_256byte_with_cta_then_strip_to_128() -> tuple[bytes, bytes]:
    """Audit literal repro: 256-byte base+CTA vs 128-byte base-only.

    The audit minimal_repro_sketch specifies a 256-byte original
    (one CTA extension at 0x80..0xFF, extension_count=1 at 0x7E, base
    checksum at 0x7F) and a 128-byte modified (extension stripped,
    extension_count=0 at 0x7E, recomputed base checksum at 0x7F).
    Pre-fix, ``diff_bytes`` returns exactly 2 records (the
    extension_count + checksum changes in the base block) and the 128
    removed extension bytes are invisible.
    """
    orig = bytearray(b"\x00" * 256)
    # Fill the CTA extension region with a recognisable non-zero
    # pattern so any silent truncation is observable.
    for i in range(0x80, 0x100):
        orig[i] = 0xCA  # arbitrary marker
    orig[0x7E] = 0x01  # extension_count = 1
    orig[0x7F] = 0xAB  # arbitrary base checksum

    mod = bytearray(b"\x00" * 128)
    mod[0x7E] = 0x00  # extension_count = 0
    mod[0x7F] = 0xCD  # arbitrary recomputed base checksum
    return bytes(orig), bytes(mod)


class TestDiffBytesReportsLengthMismatch:
    """R-S25-NARROW-DISC C.4 literal repro: 256 vs 128 byte truncation.

    Pre-fix: ``diff_bytes(orig=256, mod=128)`` iterated
    ``range(min(256, 128)) == range(128)`` and emitted exactly 2
    records — the differing bytes at 0x7E (extension_count) and 0x7F
    (base checksum). The 128 stripped extension bytes (0x80..0xFF)
    were silently dropped. The web /api/diff endpoint reported
    ``total_byte_changes = 2`` for what is in fact a 128-byte removal.

    Post-fix: a leading ``length_mismatch`` summary record AND
    per-offset records (with ``original`` populated, ``modified =
    None``) for every truncated byte are emitted, so the count is no
    longer silently understated.
    """

    def test_truncated_tail_emits_length_mismatch_and_per_byte_records(self):
        orig, mod = _make_256byte_with_cta_then_strip_to_128()
        result = diff_mod.diff_bytes(orig, mod)

        # Pre-fix this list had exactly 2 records.
        # Post-fix: 1 (length_mismatch) + 2 (base diffs at 0x7E/0x7F) +
        # 128 (stripped extension bytes 0x80..0xFF).
        assert len(result) == 1 + 2 + 128, (
            f"Expected length_mismatch + 2 base diffs + 128 tail records; "
            f"got {len(result)}"
        )

        # The length-mismatch summary record must lead the list.
        assert result[0] == {
            "offset": "length_mismatch",
            "original": "256 bytes",
            "modified": "128 bytes",
        }

        # The base-block byte changes must still be reported.
        offsets = {r["offset"] for r in result}
        assert "0x007E" in offsets
        assert "0x007F" in offsets

        # Every byte in the stripped tail must surface as a record
        # whose modified side is None — distinguishable from "byte
        # present, unchanged".
        tail = [r for r in result if isinstance(r["offset"], str)
                and r["offset"].startswith("0x")
                and int(r["offset"], 16) >= 0x80]
        assert len(tail) == 128
        for record in tail:
            assert record["modified"] is None, (
                f"Stripped tail byte must have modified=None: {record}"
            )
            assert record["original"] == "0xCA", (
                f"Tail marker byte must be reported: {record}"
            )

    def test_extended_blob_emits_per_byte_records_for_added_tail(self):
        # Symmetric direction: original shorter than modified.
        orig = bytes([0x11] * 4)
        mod = bytes([0x11, 0x11, 0x11, 0x11, 0xAA, 0xBB])
        result = diff_mod.diff_bytes(orig, mod)
        assert result == [
            {"offset": "length_mismatch", "original": "4 bytes", "modified": "6 bytes"},
            {"offset": "0x0004", "original": None, "modified": "0xAA"},
            {"offset": "0x0005", "original": None, "modified": "0xBB"},
        ]
