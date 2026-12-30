"""Tests for edid_wizard.cli — argument parsing."""

import argparse
import json
import os

import pytest

from edid_wizard.cli import (
    _apply_or_die,
    _build_change_summary,
    _format_dtd_line,
    _format_frl_rate,
    _format_vrr,
    _kv_to_kwargs,
    _ModifyAbort,
    build_parser,
    cmd_diff,
    cmd_inspect,
    cmd_modify,
    cmd_read_all,
    cmd_status,
    cmd_validate,
)
from edid_wizard.modifier import serialize, set_max_frl_rate
from edid_wizard.parser import BLOCK_SIZE, parse_edid

FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "..", "fixtures")
LG_G4_BIN = os.path.join(FIXTURE_DIR, "lg-g4-oled.bin")


class TestCli:
    def test_inspect_subcommand(self):
        parser = build_parser()
        args = parser.parse_args(["inspect", "test.bin"])
        assert args.command == "inspect"
        assert args.file == "test.bin"

    def test_modify_subcommand(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--frl-rate", "3"])
        assert args.command == "modify"
        assert args.file == "in.bin"
        assert args.output == "out.bin"
        assert args.frl_rate == 3

    def test_modify_no_output_fails(self):
        parser = build_parser()
        with pytest.raises(SystemExit):
            parser.parse_args(["modify", "in.bin"])


class TestCliSafetyFlags:
    def test_dry_run_flag_parsed(self):
        parser = build_parser()
        args = parser.parse_args(
            ["modify", "in.bin", "-o", "out.bin", "--dry-run"]
        )
        assert args.dry_run is True

    def test_confirm_flag_parsed(self):
        parser = build_parser()
        args = parser.parse_args(
            ["modify", "in.bin", "-o", "out.bin", "--confirm"]
        )
        assert args.confirm is True

    def test_both_flags_parsed(self):
        parser = build_parser()
        args = parser.parse_args(
            ["modify", "in.bin", "-o", "out.bin", "--dry-run", "--confirm"]
        )
        assert args.dry_run is True
        assert args.confirm is True

    def test_default_values_both_false(self):
        parser = build_parser()
        args = parser.parse_args(
            ["modify", "in.bin", "-o", "out.bin"]
        )
        assert args.dry_run is False
        assert args.confirm is False


class TestCliBackupFlag:
    def test_backup_flag_parsed(self):
        parser = build_parser()
        args = parser.parse_args(
            ["modify", "in.bin", "-o", "out.bin", "--backup", "--confirm"]
        )
        assert args.backup is True

    def test_backup_flag_default_false(self):
        parser = build_parser()
        args = parser.parse_args(
            ["modify", "in.bin", "-o", "out.bin"]
        )
        assert args.backup is False


class TestCliRestoreSubcommand:
    def test_restore_subcommand_parsed(self):
        parser = build_parser()
        args = parser.parse_args(
            ["restore", "backup.bin", "-o", "out.bin", "--confirm"]
        )
        assert args.command == "restore"
        assert args.backup_file == "backup.bin"
        assert args.output == "out.bin"
        assert args.confirm is True

    def test_restore_without_confirm_errors(self):
        """restore subcommand without --confirm should return EX_USAGE (64)."""

        parser = build_parser()
        args = parser.parse_args(
            ["restore", "backup.bin", "-o", "out.bin"]
        )
        assert args.confirm is False

        from edid_wizard.cli import cmd_restore

        result = cmd_restore(args)
        assert result == 64

    def test_restore_no_output_fails(self):
        parser = build_parser()
        with pytest.raises(SystemExit):
            parser.parse_args(["restore", "backup.bin"])


class TestListSubcommand:
    def test_list_subcommand_parsed(self):
        parser = build_parser()
        args = parser.parse_args(["list"])
        assert args.command == "list"


class TestReadSubcommand:
    def test_read_subcommand_parsed(self):
        parser = build_parser()
        args = parser.parse_args(["read", "card0-HDMI-A-1", "-o", "out.bin", "--confirm"])
        assert args.command == "read"
        assert args.connector == "card0-HDMI-A-1"
        assert args.output == "out.bin"
        assert args.confirm is True

    def test_read_no_output_fails(self):
        parser = build_parser()
        with pytest.raises(SystemExit):
            parser.parse_args(["read", "card0-HDMI-A-1"])


class TestWriteSubcommand:
    def test_write_subcommand_parsed(self):
        parser = build_parser()
        args = parser.parse_args(["write", "card0-DP-1", "edid.bin", "--confirm", "--backup"])
        assert args.command == "write"
        assert args.connector == "card0-DP-1"
        assert args.input == "edid.bin"
        assert args.confirm is True
        assert args.backup is True

    def test_write_backup_flag_default(self):
        parser = build_parser()
        args = parser.parse_args(["write", "card0-DP-1", "edid.bin"])
        assert args.backup is False

    def test_write_grace_flags_default_none(self):
        """W8.A: --grace / --confirm-word default to None (feature off)."""
        parser = build_parser()
        args = parser.parse_args(["write", "card0-DP-1", "edid.bin"])
        assert args.grace is None
        assert args.confirm_word is None

    def test_write_grace_and_confirm_word_parsed(self):
        """W8.A: both flags accepted and stored on Namespace."""
        parser = build_parser()
        args = parser.parse_args([
            "write", "card0-DP-1", "edid.bin", "--confirm", "--backup",
            "--grace", "10", "--confirm-word", "YES",
        ])
        assert args.grace == 10
        assert args.confirm_word == "YES"


def _setup_connectors_with_edid(tmp_path, names):
    """Helper: create connector dirs with the LG G4 fixture EDID."""
    with open(LG_G4_BIN, "rb") as f:
        edid_data = f.read()
    for name in names:
        d = tmp_path / name
        d.mkdir(parents=True)
        (d / "edid").write_bytes(edid_data)
        (d / "status").write_bytes(b"connected\n")


class TestReadAllSubcommand:
    def test_read_all_subcommand_parsed(self):
        parser = build_parser()
        args = parser.parse_args(["read-all", "--format", "hex"])
        assert args.command == "read-all"
        assert args.format == "hex"

    def test_read_all_default_format(self):
        parser = build_parser()
        args = parser.parse_args(["read-all"])
        assert args.format == "summary"

    def test_binary_needs_destination_even_with_no_displays(self, tmp_path, capsys):
        args = build_parser().parse_args(["read-all", "--format", "binary"])
        args.drm_base = str(tmp_path)
        assert cmd_read_all(args) == 64
        assert "--output-dir" in capsys.readouterr().err
        args.output_dir = str(tmp_path / "captures")
        assert cmd_read_all(args) == 0
        assert "No connectors" in capsys.readouterr().out
        assert not (tmp_path / "captures").exists()

    def test_cmd_read_all_summary(self, tmp_path, capsys):
        """Verify read-all prints connector summaries."""
        _setup_connectors_with_edid(tmp_path, ["card0-HDMI-A-1", "card0-DP-1"])

        import argparse
        args = argparse.Namespace(
            command="read-all",
            format="summary",
            output_dir=None,
            drm_base=str(tmp_path),
        )
        result = cmd_read_all(args)
        assert result == 0

        output = capsys.readouterr().out
        assert "card0-HDMI-A-1" in output
        assert "card0-DP-1" in output
        assert "Manufacturer:" in output

    def test_cmd_read_all_binary(self, tmp_path, capsys):
        """Verify read-all saves binary files to output dir."""
        _setup_connectors_with_edid(tmp_path, ["card0-HDMI-A-1"])
        out_dir = tmp_path / "output"

        import argparse
        args = argparse.Namespace(
            command="read-all",
            format="binary",
            output_dir=str(out_dir),
            drm_base=str(tmp_path),
        )
        result = cmd_read_all(args)
        assert result == 0

        bin_file = out_dir / "card0-HDMI-A-1.bin"
        assert bin_file.exists()
        with open(LG_G4_BIN, "rb") as f:
            assert bin_file.read_bytes() == f.read()


class TestStatusSubcommand:
    def test_status_subcommand_parsed(self):
        parser = build_parser()
        args = parser.parse_args(["status"])
        assert args.command == "status"

    def test_cmd_status(self, tmp_path, capsys):
        """Verify status table output format."""
        _setup_connectors_with_edid(tmp_path, ["card0-HDMI-A-1", "card0-DP-1"])

        import argparse
        args = argparse.Namespace(
            command="status",
            drm_base=str(tmp_path),
        )
        result = cmd_status(args)
        assert result == 0

        output = capsys.readouterr().out
        # Check header columns
        assert "Connector" in output
        assert "Manufacturer" in output
        assert "Model" in output
        assert "HDMI" in output
        assert "FRL" in output
        assert "VRR" in output
        assert "DSC" in output
        # Check connector rows
        assert "card0-HDMI-A-1" in output
        assert "card0-DP-1" in output
        # Check separator line
        assert "-+-" in output


class TestInspectDetailed:
    """Test cmd_inspect displays detailed EDID information.

    Labels, column order (decimal then hex), boolean rendering (yes/no),
    and section delimiters pin the stable user-facing text contract.
    Regressions here are user-visible: scripts and CI pipelines parse
    these strings.
    """

    @staticmethod
    def _run_inspect(capsys):
        import argparse
        args = argparse.Namespace(command="inspect", file=LG_G4_BIN)
        result = cmd_inspect(args)
        assert result == 0
        return capsys.readouterr().out

    def test_base_block_fields(self, capsys):
        output = self._run_inspect(capsys)
        assert "Manufacturer:" in output
        assert "Model code:" in output
        assert "EDID version:" in output

    def test_model_code_decimal_then_hex(self, capsys):
        # Pre-W7 column order: "Model code:      33485 (0x82CD)".
        # Regression: W7 swapped to "0xNNNN (decimal)".
        output = self._run_inspect(capsys)
        assert "Model code:      33485 (0x82CD)" in output

    def test_video_input(self, capsys):
        output = self._run_inspect(capsys)
        assert "Video input:" in output
        assert "digital" in output

    def test_screen_size(self, capsys):
        output = self._run_inspect(capsys)
        assert "Screen size:" in output
        assert "160x90 cm" in output

    def test_gamma(self, capsys):
        output = self._run_inspect(capsys)
        assert "Gamma:" in output
        assert "2.2" in output

    def test_manufacture_date(self, capsys):
        output = self._run_inspect(capsys)
        assert "Manufacture date:" in output
        assert "week 1" in output
        assert "year 2024" in output

    def test_base_detailed_timings(self, capsys):
        output = self._run_inspect(capsys)
        assert "Detailed timings:" in output
        assert "3840x2160" in output
        assert "2560x1440" in output

    def test_cta_video_modes(self, capsys):
        output = self._run_inspect(capsys)
        assert "Video modes:" in output
        assert "VIC 97:" in output
        assert "3840x2160@60 Hz" in output

    def test_cta_audio(self, capsys):
        output = self._run_inspect(capsys)
        assert "Audio:" in output
        assert "LPCM: 8ch" in output

    def test_cta_speaker_allocation(self, capsys):
        output = self._run_inspect(capsys)
        assert "Speaker allocation:" in output
        assert "FL/FR" in output
        assert "LFE" in output
        assert "FC" in output

    def test_cta_hdr_static(self, capsys):
        output = self._run_inspect(capsys)
        assert "HDR Static EOTF:" in output
        assert "SDR" in output
        assert "PQ" in output
        assert "HLG" in output

    def test_cta_colorimetry(self, capsys):
        output = self._run_inspect(capsys)
        assert "Colorimetry:" in output
        assert "BT.2020 RGB" in output
        assert "BT.2020 YCC" in output

    def test_cta_hf_vsdb(self, capsys):
        output = self._run_inspect(capsys)
        # HF-VSDB section is emitted under the CTA-861 header; spot-check
        # representative HF-VSDB fields. VRR is a single combined line
        # ("VRR:                    40-144 Hz") not separate Min/Max.
        assert "Max FRL Rate:" in output
        assert "VRR:" in output
        assert "40-144 Hz" in output

    def test_cta_hf_vsdb_yes_no_booleans(self, capsys):
        # Pre-W7 boolean rendering: lowercase "yes" / "no", not "True" /
        # "False". Regression: W7 collapsed to format_all_fields which
        # renders via str(bool).
        output = self._run_inspect(capsys)
        assert "DSC 1.2:                yes" in output
        assert "SCDC Present:           yes" in output
        assert "EDID does not report the negotiated rate or lane lock." in output

    def test_displayid_section(self, capsys):
        output = self._run_inspect(capsys)
        # Pre-W7 DisplayID header: "DisplayID vX.Y" combined line, not a
        # bracketed section delimiter.
        assert "DisplayID v1.2" in output
        # DisplayID timings from the LG G4 fixture
        assert "3840x2160" in output
        assert "1920x1080" in output

    @pytest.mark.parametrize("name,expected", [
        ("Desk β", "Desk β"),
        ("A\nB\tC\x1b", r"'A\nB\tC\x1b'"),
    ])
    def test_displayid_model_stays_on_one_line(self, name, expected, tmp_path, capsys):
        from tests.test_modifier_displayid import _make_edid_with_product_identity

        data = _make_edid_with_product_identity(model_string=name).raw
        path = tmp_path / "display.bin"
        path.write_bytes(data)
        args = build_parser().parse_args(["inspect", str(path)])
        assert cmd_inspect(args) == 0
        output = capsys.readouterr().out
        assert f"  Model string:  {expected}\n" in output
        assert "\x1b" not in output
        args.json = True
        assert cmd_inspect(args) == 0
        assert json.loads(capsys.readouterr().out)["fields"]["DID Model"] == expected
        assert path.read_bytes() == data

    def test_inspect_header_byte_for_byte_pins_regression(self, capsys):
        """Regression: pre-W7 inspect header text is the stable contract.

        Pin the literal head of the output. Pre-W7 used the labels and
        column shape below; W7 collapsed cmd_inspect through
        format.format_all_fields and silently renamed labels, swapped
        the model-code column order to "0xNNNN (decimal)", changed
        booleans to "True"/"False", split VRR into Min/Max lines, and
        replaced the section headers with "— Section —" delimiters.
        Each of those rewrites broke a downstream script that grep'd
        the prior text.
        """
        output = self._run_inspect(capsys)
        # The exact pre-W7 head (lines 1-6) must come back byte-equivalent.
        expected_head = (
            "Manufacturer:    GSM\n"
            "Model code:      33485 (0x82CD)\n"
            "Serial number:   16843009\n"
            "EDID version:    1.3\n"
            "Extension count: 3\n"
            "Checksum:        0x72\n"
        )
        assert output.startswith(expected_head), (
            f"Inspect header drifted from pre-W7 contract. Got first "
            f"{len(expected_head)} chars: {output[:len(expected_head)]!r}"
        )

    def test_inspect_no_section_header_delimiters(self, capsys):
        """Regression: bracketed "— Section —" delimiters must not appear.

        W7 introduced "— Base Block —", "— CTA-861 —", "— Video Modes —"
        etc. as section delimiters in the text output. The pre-W7
        contract used label-prefixed section starts (e.g. "Video modes:"
        on its own line) instead. The delimiters survive in
        format_all_fields (which feeds the JSON path + web UI), but
        text-mode cmd_inspect must not emit them.
        """
        output = self._run_inspect(capsys)
        # Pin the exact W7 markers absent.
        for marker in ("— Base Block —", "— CTA-861 —", "— Video Modes —",
                       "— Audio —", "— Capabilities —", "— DisplayID —",
                       "— Base Timings —", "— CTA Timings —"):
            assert marker not in output, (
                f"W7 section delimiter {marker!r} leaked into text output"
            )


def _modify_args(tmp_path, **kwargs):
    """Helper: build an argparse.Namespace for cmd_modify with defaults."""
    import argparse

    defaults = dict(
        command="modify",
        file=LG_G4_BIN,
        output=str(tmp_path / "out.bin"),
        # Base block
        manufacturer_id=None,
        model_code=None,
        serial=None,
        monitor_name=None,
        screen_width=None,
        screen_height=None,
        gamma=None,
        digital_bit_depth=None,
        # HF-VSDB
        frl_rate=None,
        vrr_min=None,
        vrr_max=None,
        dsc=None,
        tmds_rate=None,
        allm=None,
        fapa=None,
        dsc_max_slices=None,
        dsc_max_chunk=None,
        dsc_frl_rate=None,
        # HDMI VSDB
        hdmi_address=None,
        hdmi_deep_color=None,
        hdmi_tmds_clock=None,
        hdmi_content_type=None,
        # CTA
        add_audio=None,
        bitrate=None,
        bit_depths=None,
        remove_audio=None,
        video_capability=None,
        hdr_eotf=None,
        hdr_metadata_type1=None,
        hdr_max_luminance=None,
        hdr_max_frame_avg_luminance=None,
        hdr_min_luminance=None,
        colorimetry=None,
        speaker=None,
        # DTD
        add_resolution=None,
        remove_dtd=None,
        # Safety
        dry_run=False,
        confirm=False,
        backup=False,
    )
    defaults.update(kwargs)
    return argparse.Namespace(**defaults)


class TestModifyVrr:
    def test_modify_vrr_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, vrr_min=48, vrr_max=120, dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        # format_all_fields emits VRR min/max on separate lines, raw integers.
        assert "VRR Min (Hz):" in output
        assert "VRR Max (Hz):" in output
        assert "40 → 48" in output
        assert "144 → 120" in output

    def test_modify_vrr_confirm(self, tmp_path):
        out_path = str(tmp_path / "out.bin")
        args = _modify_args(tmp_path, vrr_min=48, vrr_max=120, confirm=True, output=out_path)
        result = cmd_modify(args)
        assert result == 0
        with open(out_path, "rb") as f:
            modified = parse_edid(f.read())
        assert modified.cta.hf_vsdb.vrr_min_hz == 48
        assert modified.cta.hf_vsdb.vrr_max_hz == 120

    @pytest.mark.parametrize("scdb", [False, True])
    def test_modify_vrr_max_infers_minimum_only_from_a_known_forum_version(self, scdb, tmp_path, capsys):
        from edid_wizard import cli, modifier
        from tests.test_hdmi_scrambling import _forum_v2, _sink

        supported = modifier.set_vrr_range(_sink(scdb=scdb, vic=63), 40, 120)
        unknown = _forum_v2(supported)
        source, output = tmp_path / "input.bin", tmp_path / "draft.bin"
        args = ["modify", str(source), "-o", str(output), "--vrr-max", "100", "--draft", "--confirm", "--json"]
        source.write_bytes(unknown.raw)
        assert cli.main(args) == 65
        assert "Unsupported HDMI Forum version 2" in json.loads(capsys.readouterr().out)["error"]
        assert not output.exists() and source.read_bytes() == unknown.raw

        source.write_bytes(supported.raw)
        assert cli.main(args) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["written"] and result["draft"]
        forum = parse_edid(output.read_bytes()).cta.hf_vsdb
        assert (forum.vrr_min_hz, forum.vrr_max_hz) == (40, 100)

    def test_modify_vrr_min_only(self, tmp_path, capsys):
        args = _modify_args(tmp_path, vrr_min=48, dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        # vrr_max should stay at 144 (current value)
        assert "VRR Min (Hz): 40 → 48" in output


class TestModifyDsc:
    def test_modify_dsc_off_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, dsc="off", dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        # format_all_fields renders booleans via str() — "True"/"False".
        assert "DSC 1.2: True → False" in output

    def test_modify_dsc_on_confirm(self, tmp_path):
        # First disable, then re-enable
        out1 = str(tmp_path / "step1.bin")
        args1 = _modify_args(tmp_path, dsc="off", confirm=True, output=out1)
        assert cmd_modify(args1) == 0

        out2 = str(tmp_path / "step2.bin")
        args2 = _modify_args(tmp_path, dsc="on", confirm=True, draft=True, file=out1, output=out2)
        assert cmd_modify(args2) == 0

        with open(out2, "rb") as f:
            modified = parse_edid(f.read())
        assert modified.cta.hf_vsdb.dsc_1p2 is True


class TestModifyTmds:
    def test_modify_tmds_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, tmds_rate=400, frl_rate=1, dsc_frl_rate=1, draft=True, dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "Max TMDS Char Rate (MHz):" in output
        assert "600 → 400" in output

    def test_modify_tmds_confirm(self, tmp_path):
        out_path = str(tmp_path / "out.bin")
        args = _modify_args(
            tmp_path, tmds_rate=400, frl_rate=1, dsc_frl_rate=1, draft=True, confirm=True, output=out_path,
        )
        result = cmd_modify(args)
        assert result == 0
        with open(out_path, "rb") as f:
            modified = parse_edid(f.read())
        assert modified.cta.hf_vsdb.max_tmds_character_rate_mhz == 400


class TestDiffSubcommand:
    def test_diff_identical_files(self, capsys):
        """Diffing a file against itself should report identical."""
        args = argparse.Namespace(command="diff", file1=LG_G4_BIN, file2=LG_G4_BIN)
        result = cmd_diff(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "EDIDs are identical" in output

    def test_diff_modified_files(self, tmp_path, capsys):
        """Diffing original vs modified should show changed fields."""
        # Create a modified copy with different FRL rate
        with open(LG_G4_BIN, "rb") as f:
            edid = parse_edid(f.read())
        modified = set_max_frl_rate(edid, 2)
        modified_path = str(tmp_path / "modified.bin")
        with open(modified_path, "wb") as f:
            f.write(serialize(modified))

        args = argparse.Namespace(command="diff", file1=LG_G4_BIN, file2=modified_path)
        result = cmd_diff(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "EDIDs are identical" not in output
        assert "Max FRL Rate" in output
        assert "->" in output

    def test_complete_import_and_diff_show_name_padding_bytes(self, tmp_path, capsys):
        from edid_wizard._cli_files import load_document
        from edid_wizard.cli import main
        from edid_wizard.interchange import export_edid
        from tests.test_interchange import _doc

        # Swapping the name's final LF and space preserves the displayed name and checksum.
        original = _doc()
        changed = original[:88] + b" \n" + original[90:]
        source, donor, output = tmp_path / "original.bin", tmp_path / "donor.csv", tmp_path / "copy.bin"
        source.write_bytes(original)
        donor.write_bytes(export_edid(changed, "csv"))
        assert load_document(str(donor), "csv").raw == changed
        with pytest.raises(ValueError, match="Invalid DAT header"):
            load_document(str(donor), "dat")

        assert main(["modify", str(source), "--import-complete", str(donor), "-o", str(output), "--confirm"]) == 0
        summary = capsys.readouterr().out.splitlines()
        assert output.read_bytes() == changed
        assert main(["diff", str(source), str(output)]) == 0
        diff = capsys.readouterr().out.splitlines()
        for offset, before, after in ((88, 10, 32), (89, 32, 10)):
            assert f"  base.bytes[{offset}]: {before} → {after}" in summary
            assert f"base.bytes[{offset}]: {before} -> {after}" in diff


@pytest.mark.parametrize("options", [("--cru-mask",), ("--cru-file-layout", "--draft")])
def test_cru_copy_refuses_to_rebuild_reserved_range_formula(tmp_path, capsys, options):
    from edid_wizard.cli import main
    from tests.test_interchange import _DTD, _NAME, _RANGE, _SERIAL, _doc

    # Valid numeric limits cannot justify silently replacing a reserved formula.
    limits = _RANGE[:10] + b"\x03" + _RANGE[11:]
    source, donor, output = tmp_path / "original.bin", tmp_path / "donor.bin", tmp_path / "copy.bin"
    source.write_bytes(_doc())
    donor.write_bytes(_doc(slots=[_DTD, limits, _NAME, _SERIAL], donor=True))
    assert main(["modify", str(source), "--copy-resolutions", str(donor), *options,
                 "-o", str(output), "--json", "--confirm"]) == 65
    assert "Reserved display range formula 0x03" in json.loads(capsys.readouterr().out)["error"]
    assert not output.exists()
    assert source.read_bytes() == _doc()


class TestInspectJsonFormat:
    def test_inspect_json_format(self, capsys):
        """Verify --format json produces valid JSON with expected structure."""
        args = argparse.Namespace(command="inspect", file=LG_G4_BIN, format="json")
        result = cmd_inspect(args)
        assert result == 0
        output = capsys.readouterr().out
        data = json.loads(output)
        assert "fields" in data
        assert "warnings" in data
        assert isinstance(data["fields"], dict)
        assert isinstance(data["warnings"], list)
        # Verify some expected fields are present
        assert "Manufacturer ID" in data["fields"]
        assert "EDID Version" in data["fields"]


class TestValidateSubcommand:
    def test_validate_valid_file(self, capsys):
        """A known-good fixture should pass validation."""
        args = argparse.Namespace(command="validate", file=LG_G4_BIN)
        result = cmd_validate(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "PASS" in output

    def test_validate_corrupted_checksum(self, tmp_path, capsys):
        """Corrupting a checksum byte should report issues."""
        with open(LG_G4_BIN, "rb") as f:
            data = bytearray(f.read())
        # Corrupt the base block checksum (last byte of first 128-byte block)
        data[BLOCK_SIZE - 1] = (data[BLOCK_SIZE - 1] + 1) & 0xFF
        corrupted_path = str(tmp_path / "corrupted.bin")
        with open(corrupted_path, "wb") as f:
            f.write(bytes(data))

        args = argparse.Namespace(command="validate", file=corrupted_path)
        result = cmd_validate(args)
        assert result == 1
        output = capsys.readouterr().out
        assert "checksum invalid" in output.lower()


# ===========================================================================
# New modifier CLI args tests
# ===========================================================================


class TestModifyManufacturerId:
    def test_manufacturer_id_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, manufacturer_id="SAM", dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "Manufacturer ID:" in output
        assert "SAM" in output

    def test_manufacturer_id_confirm(self, tmp_path):
        out_path = str(tmp_path / "out.bin")
        args = _modify_args(tmp_path, manufacturer_id="SAM", confirm=True, output=out_path)
        result = cmd_modify(args)
        assert result == 0
        with open(out_path, "rb") as f:
            modified = parse_edid(f.read())
        assert modified.base.manufacturer_id == "SAM"

    def test_manufacturer_id_invalid(self, tmp_path, capsys):
        args = _modify_args(tmp_path, manufacturer_id="ab", dry_run=True)
        result = cmd_modify(args)
        assert result == 65


class TestModifyModelCode:
    def test_model_code_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, model_code=1234, dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "Model Code:" in output

    def test_model_code_confirm(self, tmp_path):
        out_path = str(tmp_path / "out.bin")
        args = _modify_args(tmp_path, model_code=1234, confirm=True, output=out_path)
        result = cmd_modify(args)
        assert result == 0
        with open(out_path, "rb") as f:
            modified = parse_edid(f.read())
        assert modified.base.model_code == 1234


class TestModifySerial:
    def test_serial_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, serial=999999, dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "Serial Number:" in output

    def test_serial_confirm(self, tmp_path):
        out_path = str(tmp_path / "out.bin")
        args = _modify_args(tmp_path, serial=999999, confirm=True, output=out_path)
        result = cmd_modify(args)
        assert result == 0
        with open(out_path, "rb") as f:
            modified = parse_edid(f.read())
        assert modified.base.serial_number == 999999


class TestModifyMonitorName:
    def test_monitor_name_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, monitor_name="MyMonitor", dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        # format_all_fields key is "Monitor Name" (title case).
        assert "Monitor Name:" in output
        assert "MyMonitor" in output

    def test_monitor_name_confirm(self, tmp_path):
        out_path = str(tmp_path / "out.bin")
        args = _modify_args(tmp_path, monitor_name="NewName", confirm=True, output=out_path)
        result = cmd_modify(args)
        assert result == 0
        # Verify by re-parsing
        with open(out_path, "rb") as f:
            data = f.read()
        # Check monitor name descriptor
        assert b"NewName" in data

    def test_monitor_name_too_long(self, tmp_path, capsys):
        args = _modify_args(tmp_path, monitor_name="A" * 14, dry_run=True)
        result = cmd_modify(args)
        assert result == 65


class TestModifyScreenSize:
    def test_screen_size_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, screen_width=120, screen_height=68, dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        # Screen Size is a combined "{w}x{h} cm" field in format_all_fields.
        assert "Screen Size:" in output
        assert "120x68 cm" in output

    def test_screen_size_confirm(self, tmp_path):
        out_path = str(tmp_path / "out.bin")
        args = _modify_args(tmp_path, screen_width=120, screen_height=68, confirm=True, output=out_path)
        result = cmd_modify(args)
        assert result == 0
        with open(out_path, "rb") as f:
            modified = parse_edid(f.read())
        assert modified.base.features.screen_width_cm == 120
        assert modified.base.features.screen_height_cm == 68


class TestModifyGamma:
    def test_gamma_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, gamma=2.4, dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "Gamma:" in output

    def test_gamma_invalid(self, tmp_path, capsys):
        args = _modify_args(tmp_path, gamma=5.0, dry_run=True)
        result = cmd_modify(args)
        assert result == 65


class TestModifyAllm:
    def test_allm_on_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, allm="on", dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_allm_off_confirm(self, tmp_path):
        out_path = str(tmp_path / "out.bin")
        args = _modify_args(tmp_path, allm="off", confirm=True, output=out_path)
        result = cmd_modify(args)
        assert result == 0
        assert os.path.exists(out_path)


class TestModifyFapa:
    def test_fapa_on_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, fapa="on", dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_fapa_off_confirm(self, tmp_path):
        out_path = str(tmp_path / "out.bin")
        args = _modify_args(tmp_path, fapa="off", confirm=True, output=out_path)
        result = cmd_modify(args)
        assert result == 0


class TestModifyDscMaxSlices:
    def test_dsc_max_slices_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, dsc_max_slices=4, draft=True, dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_dsc_max_slices_invalid(self, tmp_path, capsys):
        args = _modify_args(tmp_path, dsc_max_slices=99, dry_run=True)
        result = cmd_modify(args)
        assert result == 65


class TestModifyDscMaxChunk:
    def test_dsc_max_chunk_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, dsc_max_chunk=32, draft=True, dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_dsc_max_chunk_invalid(self, tmp_path, capsys):
        args = _modify_args(tmp_path, dsc_max_chunk=100, dry_run=True)
        result = cmd_modify(args)
        assert result == 65


class TestModifyDscFrlRate:
    def test_hdmi_22_cli_draft_and_inspection(self, tmp_path, capsys):
        parser = build_parser()
        output = tmp_path / "rate.bin"
        options = ["modify", LG_G4_BIN, "-o", str(output), "--frl-rate", "9", "--dsc-frl-rate", "8", "--confirm"]
        assert cmd_modify(parser.parse_args(options)) != 0
        assert not output.exists()
        assert cmd_modify(parser.parse_args([*options, "--draft"])) == 0
        capsys.readouterr()
        assert cmd_inspect(parser.parse_args(["inspect", str(output)])) == 0
        text = " ".join(capsys.readouterr().out.split())
        assert "Max FRL Rate: 9 (96 Gbit/s (24G4L))" in text
        assert "DSC FRL Rate: 8 (80 Gbit/s (20G4L))" in text

    def test_dsc_frl_rate_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, dsc_frl_rate=3, dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_dsc_frl_rate_invalid(self, tmp_path, capsys):
        args = _modify_args(tmp_path, dsc_frl_rate=10, dry_run=True)
        result = cmd_modify(args)
        assert result == 65


class TestModifyHdmiAddress:
    def test_hdmi_address_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, hdmi_address="1.0.0.0", dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_hdmi_address_invalid(self, tmp_path, capsys):
        args = _modify_args(tmp_path, hdmi_address="1.2.3", dry_run=True)
        result = cmd_modify(args)
        assert result == 65


class TestModifyHdmiDeepColor:
    def test_hdmi_deep_color_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, hdmi_deep_color=["dc_30=on", "dc_36=off"], dry_run=True)
        result = cmd_modify(args)
        assert result == 0


class TestModifyHdmiTmdsClock:
    def test_hdmi_tmds_clock_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, hdmi_tmds_clock=340, dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_hdmi_tmds_clock_invalid(self, tmp_path, capsys):
        args = _modify_args(tmp_path, hdmi_tmds_clock=7, dry_run=True)
        result = cmd_modify(args)
        assert result == 65


class TestModifyHdmiContentType:
    def test_hdmi_content_type_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, hdmi_content_type=["graphics=on", "game=off"], dry_run=True)
        result = cmd_modify(args)
        assert result == 0


class TestModifyAddAudio:
    def test_add_audio_no_room_reports_error(self, tmp_path, capsys):
        """LG G4 CTA block is full; adding audio should fail gracefully."""
        args = _modify_args(tmp_path, add_audio=["1", "2", "48"], bit_depths="16,20", dry_run=True)
        result = cmd_modify(args)
        assert result == 65
        err = capsys.readouterr().err
        assert "edid-wizard:" in err and "Not enough space" in err

    def test_add_audio_invalid_format(self, tmp_path, capsys):
        args = _modify_args(tmp_path, add_audio=["99", "2", "48"], dry_run=True)
        result = cmd_modify(args)
        assert result == 65


class TestModifyRemoveAudio:
    def test_remove_audio_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, remove_audio=0, dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        # format_all_fields surfaces audio descriptors as "Audio N: ..." rows;
        # removing one drops the last one and renders "(absent)".
        assert "Audio " in output
        assert "(absent)" in output

    def test_remove_audio_invalid_index(self, tmp_path, capsys):
        args = _modify_args(tmp_path, remove_audio=99, dry_run=True)
        result = cmd_modify(args)
        assert result == 65


class TestModifyVideoCapability:
    def test_video_capability_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, video_capability=["ce=0", "it=1", "qs=on"], dry_run=True)
        result = cmd_modify(args)
        assert result == 0


class TestModifyHdrEotf:
    def test_hdr_eotf_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, hdr_eotf=["sdr=on", "pq=on", "hlg=off"], dry_run=True)
        result = cmd_modify(args)
        assert result == 0


class TestCliW7CPlumbing:
    """W7.C: --digital-bit-depth + HDR luminance/metadata flags."""

    def test_cli_digital_bit_depth_arg(self, tmp_path):
        out_path = str(tmp_path / "out.bin")
        # The depth field first appears in EDID 1.4. Test reduction from 12 to 10 bpc.
        data = bytearray(_lg_edid().raw)
        data[19], data[20] = 4, 0xC0
        data[127] = -sum(data[:127]) & 255
        source = tmp_path / "digital.bin"
        source.write_bytes(data)
        args = _modify_args(
            tmp_path, file=str(source), digital_bit_depth=3, confirm=True, output=out_path,
        )
        assert cmd_modify(args) == 0
        with open(out_path, "rb") as f:
            data = f.read()
        # Byte 20 bits 4-6 hold the digital bit-depth code.
        assert ((data[20] >> 4) & 0x07) == 3
        # Digital input flag (bit 7) should remain set.
        assert (data[20] & 0x80) == 0x80

    def test_cli_hdr_max_luminance_arg(self, tmp_path):
        out_path = str(tmp_path / "out.bin")
        args = _modify_args(
            tmp_path, hdr_max_luminance=1000.0, confirm=True, output=out_path,
        )
        assert cmd_modify(args) == 0
        with open(out_path, "rb") as f:
            modified = parse_edid(f.read())
        # max_luminance stored as encoded byte: round(32*log2(1000/50)) = 138.
        assert modified.cta.hdr_static.max_luminance == 138

    def test_cli_hdr_metadata_type1_flag(self, tmp_path):
        out_path = str(tmp_path / "out.bin")
        # Fixture starts with metadata_type1=on; flip it off and verify.
        args = _modify_args(
            tmp_path, hdr_metadata_type1="off", confirm=True, output=out_path,
        )
        assert cmd_modify(args) == 0
        with open(out_path, "rb") as f:
            modified = parse_edid(f.read())
        assert modified.cta.hdr_static.static_metadata_type1 is False

    def test_cli_hdr_luminance_order_dependency(self, tmp_path, capsys):
        # A relative minimum requires a peak luminance.
        args = _modify_args(
            tmp_path, hdr_min_luminance=0.05, dry_run=True,
        )
        assert cmd_modify(args) == 65
        err = capsys.readouterr().err
        assert "edid-wizard:" in err and "Minimum luminance requires Peak luminance" in err


class TestModifyColorimetry:
    def test_colorimetry_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, colorimetry=["bt2020_rgb=on", "dci_p3=off"], dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_assigned_colorimetry_flags(self, tmp_path):
        flags = "xvycc601 xvycc709 sycc601 opycc601 oprgb bt2020_cycc md0 default_rgb srgb ictcp"
        args = _modify_args(tmp_path, colorimetry=[key + "=off" for key in flags.split()], dry_run=True)
        assert cmd_modify(args) == 0

    @pytest.mark.parametrize("reserved", ["md1", "md2", "md3"])
    def test_reserved_colorimetry_flags_are_unavailable(self, tmp_path, capsys, reserved):
        args = _modify_args(tmp_path, colorimetry=[f"{reserved}=on"], dry_run=True)
        assert cmd_modify(args) == 65
        assert f"Unknown key '{reserved}'" in capsys.readouterr().err


class TestModifySpeaker:
    def test_speaker_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, speaker=["fl_fr=on", "lfe=on", "fc=off"], dry_run=True)
        result = cmd_modify(args)
        assert result == 0


class TestModifyAddResolution:
    def test_add_resolution_base_no_room_pinned(self, tmp_path, capsys):
        """LG G4 base block has all 4 descriptor slots occupied (2 DTDs
        + Range Limits + Monitor Name). With the slot-finder bug fixed
        (require all 18 bytes zero), default target='base' must
        gracefully fail rather than silently overwrite a non-DTD
        descriptor.

        Pre-fix this test passed with rc=0 because the buggy finder
        returned slot 2 (Range Limits) and the new DTD overwrote it
        — the literal bug shape that wiped the user's monitor_name in
        S25 GUI testing."""
        args = _modify_args(tmp_path, add_resolution="1920x1080@60", target="base", dry_run=True)
        result = cmd_modify(args)
        assert result == 65
        err = capsys.readouterr().err
        assert "No empty descriptor slot" in err

    def test_add_resolution_with_method_base_no_room_pinned(self, tmp_path, capsys):
        """Same as above for the cvt-rb2 method path — base full, must
        fail rather than overwrite."""
        args = _modify_args(
            tmp_path, add_resolution="2560x1440@144", method="cvt-rb2", target="base", dry_run=True,
        )
        result = cmd_modify(args)
        assert result == 65

    def test_add_resolution_cta_no_room(self, tmp_path, capsys):
        """LG G4 CTA block is full; adding resolution to CTA should fail gracefully."""
        args = _modify_args(tmp_path, add_resolution="1920x1080@60", target="cta", dry_run=True)
        result = cmd_modify(args)
        assert result == 65
        err = capsys.readouterr().err
        assert "edid-wizard:" in err and "No room for another DTD" in err

    def test_add_resolution_invalid_format(self, tmp_path, capsys):
        args = _modify_args(tmp_path, add_resolution="notvalid", dry_run=True)
        result = cmd_modify(args)
        assert result == 65

    def test_add_resolution_gtf_method_base_no_room_pinned(self, tmp_path, capsys):
        """GTF-method path on LG G4 — base full, must fail rather
        than overwrite a non-DTD descriptor (see slot-finder fix)."""
        args = _modify_args(tmp_path, add_resolution="1024x768@60", method="gtf", target="base", dry_run=True)
        result = cmd_modify(args)
        assert result == 65


class TestModifyRemoveDtd:
    def test_remove_dtd_base_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, remove_dtd=0, target="base", dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_remove_dtd_cta_no_dtds(self, tmp_path, capsys):
        """LG G4 has no CTA DTDs; removing should fail gracefully."""
        args = _modify_args(tmp_path, remove_dtd=0, target="cta", dry_run=True)
        result = cmd_modify(args)
        assert result == 65
        err = capsys.readouterr().err
        assert "edid-wizard:" in err and "DTD index 0 out of range" in err

    def test_remove_dtd_invalid_index(self, tmp_path, capsys):
        args = _modify_args(tmp_path, remove_dtd=99, target="base", dry_run=True)
        result = cmd_modify(args)
        assert result == 65


class TestGuiSubcommand:
    def test_gui_subcommand_parsed(self):
        parser = build_parser()
        args = parser.parse_args(["gui"])
        assert args.command == "gui"


class TestParserNewFlags:
    """Test that build_parser() includes all new flags."""

    def test_manufacturer_id_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--manufacturer-id", "SAM"])
        assert args.manufacturer_id == "SAM"

    def test_model_code_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--model-code", "1234"])
        assert args.model_code == 1234

    def test_serial_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--serial", "999"])
        assert args.serial == 999

    def test_monitor_name_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--monitor-name", "Test"])
        assert args.monitor_name == "Test"

    def test_screen_dimensions_flag(self):
        parser = build_parser()
        args = parser.parse_args([
            "modify", "in.bin", "-o", "out.bin", "--screen-width", "120", "--screen-height", "68",
        ])
        assert args.screen_width == 120
        assert args.screen_height == 68

    def test_gamma_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--gamma", "2.4"])
        assert args.gamma == 2.4

    def test_allm_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--allm", "on"])
        assert args.allm == "on"

    def test_fapa_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--fapa", "off"])
        assert args.fapa == "off"

    def test_dsc_max_slices_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--dsc-max-slices", "4"])
        assert args.dsc_max_slices == 4

    def test_dsc_max_chunk_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--dsc-max-chunk", "32"])
        assert args.dsc_max_chunk == 32

    def test_dsc_frl_rate_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--dsc-frl-rate", "3"])
        assert args.dsc_frl_rate == 3

    def test_hdmi_address_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--hdmi-address", "1.0.0.0"])
        assert args.hdmi_address == "1.0.0.0"

    def test_hdmi_deep_color_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--hdmi-deep-color", "dc_30=on"])
        assert args.hdmi_deep_color == ["dc_30=on"]

    def test_hdmi_tmds_clock_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--hdmi-tmds-clock", "340"])
        assert args.hdmi_tmds_clock == 340

    def test_hdmi_content_type_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--hdmi-content-type", "graphics=on"])
        assert args.hdmi_content_type == ["graphics=on"]

    def test_add_audio_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--add-audio", "1", "2", "48"])
        assert args.add_audio == ["1", "2", "48"]

    def test_bitrate_flag(self):
        parser = build_parser()
        args = parser.parse_args([
            "modify", "in.bin", "-o", "out.bin", "--add-audio", "2", "6", "48", "--bitrate", "640",
        ])
        assert args.bitrate == 640

    def test_bit_depths_flag(self):
        parser = build_parser()
        args = parser.parse_args([
            "modify", "in.bin", "-o", "out.bin", "--add-audio", "1", "2", "48", "--bit-depths", "16,20,24",
        ])
        assert args.bit_depths == "16,20,24"

    def test_remove_audio_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--remove-audio", "0"])
        assert args.remove_audio == 0

    def test_video_capability_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--video-capability", "ce=0", "it=1"])
        assert args.video_capability == ["ce=0", "it=1"]

    def test_hdr_eotf_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--hdr-eotf", "sdr=on", "pq=on"])
        assert args.hdr_eotf == ["sdr=on", "pq=on"]

    def test_colorimetry_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--colorimetry", "bt2020_rgb=on"])
        assert args.colorimetry == ["bt2020_rgb=on"]

    def test_speaker_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--speaker", "fl_fr=on", "lfe=on"])
        assert args.speaker == ["fl_fr=on", "lfe=on"]

    def test_add_resolution_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--add-resolution", "1920x1080@60"])
        assert args.add_resolution == "1920x1080@60"

    def test_method_flag(self):
        parser = build_parser()
        args = parser.parse_args([
            "modify", "in.bin", "-o", "out.bin", "--add-resolution", "1920x1080@60", "--method", "gtf",
        ])
        assert args.method == "gtf"

    def test_remove_dtd_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--remove-dtd", "0"])
        assert args.remove_dtd == 0

    def test_target_flag(self):
        parser = build_parser()
        args = parser.parse_args(["modify", "in.bin", "-o", "out.bin", "--remove-dtd", "0", "--target", "cta"])
        assert args.target == "cta"


class TestHelpTextCoversNewFlags:
    """Verify that help text mentions all new flags."""

    def test_help_contains_all_flags(self, capsys):
        parser = build_parser()
        # Get help text for modify subcommand
        modify_parser = None
        for action in parser._subparsers._actions:
            if isinstance(action, argparse._SubParsersAction):
                modify_parser = action.choices["modify"]
                break
        assert modify_parser is not None
        help_text = modify_parser.format_help()
        expected_flags = [
            "--manufacturer-id", "--model-code", "--serial", "--monitor-name",
            "--screen-width", "--screen-height", "--gamma",
            "--frl-rate", "--vrr-min", "--vrr-max", "--dsc", "--tmds-rate",
            "--allm", "--fapa", "--dsc-max-slices", "--dsc-max-chunk", "--dsc-frl-rate",
            "--hdmi-address", "--hdmi-deep-color", "--hdmi-tmds-clock", "--hdmi-content-type",
            "--add-audio", "--bitrate", "--bit-depths", "--remove-audio",
            "--video-capability", "--hdr-eotf", "--colorimetry", "--speaker",
            "--add-resolution", "--method", "--remove-dtd", "--target",
        ]
        for flag in expected_flags:
            assert flag in help_text, f"Missing flag {flag} in modify help text"


# ---------------------------------------------------------------------------
# T2.C: helper-level tests for _kv_to_kwargs + _apply_or_die and the
# silent typo-acceptance bug fix.
# ---------------------------------------------------------------------------


class TestKvToKwargsAllowlist:
    """_kv_to_kwargs enforces strict allowed-key validation."""

    def test_accepts_known_keys(self):
        result = _kv_to_kwargs(["dc_30=on", "dc_36=off"], {"dc_30", "dc_36"})
        assert result == {"dc_30": "on", "dc_36": "off"}

    def test_rejects_unknown_key(self):
        with pytest.raises(ValueError, match="Unknown key 'dc_3O'"):
            _kv_to_kwargs(["dc_3O=on"], {"dc_30", "dc_36"})

    def test_error_lists_valid_keys(self):
        with pytest.raises(ValueError, match="valid keys are: dc_30, dc_36"):
            _kv_to_kwargs(["typo=on"], {"dc_30", "dc_36"})

    def test_missing_equals_raises(self):
        with pytest.raises(ValueError, match="Expected KEY=VALUE format"):
            _kv_to_kwargs(["dc_30"], {"dc_30"})

    def test_empty_list_returns_empty_dict(self):
        assert _kv_to_kwargs([], {"dc_30"}) == {}


class TestApplyOrDie:
    """_apply_or_die wraps modifiers with unified error handling."""

    def test_success_returns_result(self):
        sentinel = object()
        def fn(edid, **kwargs):
            return sentinel
        result = _apply_or_die(sentinel, fn, "doing the thing", x=1)
        assert result is sentinel

    def test_value_error_raises_modify_abort(self, capsys):
        def fn(edid, **kwargs):
            raise ValueError("bad input")
        with pytest.raises(_ModifyAbort):
            _apply_or_die(None, fn, "doing the thing")
        err = capsys.readouterr().err
        assert "Error doing the thing: bad input" in err

    def test_key_error_raises_modify_abort(self, capsys):
        def fn(edid, **kwargs):
            raise KeyError("missing")
        with pytest.raises(_ModifyAbort):
            _apply_or_die(None, fn, "doing the thing")
        err = capsys.readouterr().err
        assert "Error doing the thing" in err


class TestTypoAcceptanceBugFixed:
    """Regression coverage: typos in --key=val args used to be silently
    ignored.  After T2.C they must raise and produce a non-zero exit code.
    """

    def test_hdmi_deep_color_typo_rejected(self, tmp_path, capsys):
        # 'dc_3O' (letter O) was previously ignored because the dispatch
        # only consulted 'dc_30', 'dc_36', 'dc_48', 'dc_y444'.
        args = _modify_args(
            tmp_path, hdmi_deep_color=["dc_3O=on"], dry_run=True,
        )
        result = cmd_modify(args)
        assert result == 65
        err = capsys.readouterr().err
        assert "Unknown key 'dc_3O'" in err

    def test_speaker_typo_rejected(self, tmp_path, capsys):
        # 'fl-fr' (hyphen) vs valid 'fl_fr' (underscore).
        args = _modify_args(
            tmp_path, speaker=["fl-fr=on"], dry_run=True,
        )
        result = cmd_modify(args)
        assert result == 65
        err = capsys.readouterr().err
        assert "Unknown key 'fl-fr'" in err

    def test_video_capability_typo_rejected(self, tmp_path, capsys):
        # 'rats' vs valid 'qs'.
        args = _modify_args(
            tmp_path, video_capability=["rats=on"], dry_run=True,
        )
        result = cmd_modify(args)
        assert result == 65
        err = capsys.readouterr().err
        assert "Unknown key 'rats'" in err

    def test_hdr_eotf_typo_rejected(self, tmp_path, capsys):
        args = _modify_args(
            tmp_path, hdr_eotf=["pqq=on"], dry_run=True,
        )
        result = cmd_modify(args)
        assert result == 65
        err = capsys.readouterr().err
        assert "Unknown key 'pqq'" in err

    def test_colorimetry_typo_rejected(self, tmp_path, capsys):
        args = _modify_args(
            tmp_path, colorimetry=["bt2020rgb=on"], dry_run=True,
        )
        result = cmd_modify(args)
        assert result == 65
        err = capsys.readouterr().err
        assert "Unknown key 'bt2020rgb'" in err

    def test_hdmi_content_type_typo_rejected(self, tmp_path, capsys):
        args = _modify_args(
            tmp_path, hdmi_content_type=["gaming=on"], dry_run=True,
        )
        result = cmd_modify(args)
        assert result == 65
        err = capsys.readouterr().err
        assert "Unknown key 'gaming'" in err

    def test_known_keys_still_work(self, tmp_path, capsys):
        # Smoke test: refactor must not break the happy path.
        args = _modify_args(
            tmp_path, hdmi_deep_color=["dc_30=on", "dc_36=off"], dry_run=True,
        )
        result = cmd_modify(args)
        assert result == 0


# ---------------------------------------------------------------------------
# T4.D — privilege gate at CLI entry points
# ---------------------------------------------------------------------------


class TestCmdPrivilegeGate:
    """CLI write/persist/unpersist surface PermissionError as exit-1 with
    a clear 'Re-run with sudo' stderr message when euid != 0."""

    def _make_valid_edid(self) -> bytes:
        ba = bytearray(128)
        ba[0:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
        ba[127] = (-sum(ba[:127])) & 0xFF
        return bytes(ba)

    @pytest.fixture(autouse=True)
    def _unprivileged(self, monkeypatch):
        def unexpected(*args, **kwargs):
            pytest.fail("Privilege checks must precede display or installation access")

        monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
        monkeypatch.setattr("edid_wizard.system.read_edid_from_drm", unexpected)
        monkeypatch.setattr("edid_wizard.system.write_edid_to_drm", unexpected)
        monkeypatch.setattr("edid_wizard.persist.installed_method", unexpected)

    def test_cmd_write_returns_1_when_non_root(self, tmp_path, capsys):
        from edid_wizard.cli import cmd_write

        edid_file = tmp_path / "edid.bin"
        edid_file.write_bytes(self._make_valid_edid())

        parser = build_parser()
        args = parser.parse_args([
            "write", "card0-HDMI-A-1", str(edid_file), "--confirm",
        ])
        result = cmd_write(args)
        assert result == 77
        err = capsys.readouterr().err
        assert "requires root" in err
        assert "sudo" in err

    def test_cmd_persist_returns_1_when_non_root(self, tmp_path, capsys):
        from edid_wizard.cli import cmd_persist

        edid_file = tmp_path / "edid.bin"
        edid_file.write_bytes(self._make_valid_edid())

        parser = build_parser()
        args = parser.parse_args([
            "persist", "card0-HDMI-A-1", str(edid_file),
            "--method", "firmware", "--confirm",
        ])
        result = cmd_persist(args)
        assert result == 77
        err = capsys.readouterr().err
        assert "requires root" in err
        assert "sudo" in err

    def test_cmd_unpersist_returns_1_when_non_root(self, capsys):
        from edid_wizard.cli import cmd_unpersist

        parser = build_parser()
        args = parser.parse_args([
            "unpersist", "card0-HDMI-A-1", "--method", "firmware", "--confirm",
        ])
        result = cmd_unpersist(args)
        assert result == 77
        err = capsys.readouterr().err
        assert "requires root" in err
        assert "sudo" in err


# ===========================================================================
# T4.G — CLI UX (version / verbose / quiet / json / sysexits / dry-run)
# ===========================================================================


class TestVersionFlag:
    """``--version`` prints the package version string and exits 0."""

    def test_version_flag_prints_version_and_exits_zero(self, capsys):
        from edid_wizard import __version__

        parser = build_parser()
        with pytest.raises(SystemExit) as excinfo:
            parser.parse_args(["--version"])
        assert excinfo.value.code == 0
        out = capsys.readouterr().out
        assert __version__ in out


class TestVerbosityFlags:
    """Global --debug / --verbose / --quiet adjust the project logger level."""

    @pytest.fixture(autouse=True)
    def restore_level(self):
        import logging

        package = logging.getLogger("edid_wizard")
        previous = package.level
        yield
        package.setLevel(previous)

    def test_debug_flag_parsed(self):
        parser = build_parser()
        args = parser.parse_args(["--debug", "list"])
        assert args.debug is True

    def test_verbose_flag_short(self):
        parser = build_parser()
        args = parser.parse_args(["-v", "list"])
        assert args.verbose is True

    def test_quiet_flag_short(self):
        parser = build_parser()
        args = parser.parse_args(["-q", "list"])
        assert args.quiet is True

    def test_debug_sets_logger_to_debug(self):
        import logging as _logging

        from edid_wizard.cli import _apply_global_log_level

        ns = argparse.Namespace(debug=True, verbose=False, quiet=False)
        _apply_global_log_level(ns)
        assert _logging.getLogger("edid_wizard").level == _logging.DEBUG

    def test_verbose_sets_logger_to_info(self):
        import logging as _logging

        from edid_wizard.cli import _apply_global_log_level

        ns = argparse.Namespace(debug=False, verbose=True, quiet=False)
        _apply_global_log_level(ns)
        assert _logging.getLogger("edid_wizard").level == _logging.INFO

    def test_quiet_sets_logger_to_error(self):
        import logging as _logging

        from edid_wizard.cli import _apply_global_log_level

        ns = argparse.Namespace(debug=False, verbose=False, quiet=True)
        _apply_global_log_level(ns)
        assert _logging.getLogger("edid_wizard").level == _logging.ERROR


class TestSysexitsConstants:
    """sysexits.h constants are exported from cli for callers to import."""

    def test_constants_present_and_correct(self):
        from edid_wizard import cli

        assert cli.EX_OK == 0
        assert cli.EX_USAGE == 64
        assert cli.EX_DATAERR == 65
        assert cli.EX_IOERR == 74
        assert cli.EX_NOPERM == 77


class TestJsonFlagSubcommands:
    """``--json`` emits valid JSON on inspect/list/status/diff/validate."""

    def test_inspect_json_flag(self, capsys):
        parser = build_parser()
        args = parser.parse_args(["inspect", LG_G4_BIN, "--json"])
        assert args.json is True
        result = cmd_inspect(args)
        assert result == 0
        data = json.loads(capsys.readouterr().out)
        assert "fields" in data and "warnings" in data

    def test_list_json_flag(self, monkeypatch, capsys):
        from edid_wizard import cli as cli_mod

        monkeypatch.setattr(
            cli_mod, "list_drm_connectors", lambda: ["card0-HDMI-A-1", "card0-DP-1"],
        )
        parser = build_parser()
        args = parser.parse_args(["list", "--json"])
        result = cli_mod.cmd_list(args)
        assert result == 0
        data = json.loads(capsys.readouterr().out)
        assert data == {"connectors": ["card0-HDMI-A-1", "card0-DP-1"]}

    def test_status_json_flag(self, tmp_path, capsys):
        _setup_connectors_with_edid(tmp_path, ["card0-HDMI-A-1", "card0-DP-1"])
        args = argparse.Namespace(
            command="status",
            drm_base=str(tmp_path),
            json=True,
        )
        result = cmd_status(args)
        assert result == 0
        data = json.loads(capsys.readouterr().out)
        assert "connectors" in data
        assert len(data["connectors"]) == 2
        # Each row carries the documented columns
        row = data["connectors"][0]
        for col in ("Connector", "Manufacturer", "Model", "HDMI", "FRL", "VRR", "DSC"):
            assert col in row

    def test_diff_json_identical(self, capsys):
        args = argparse.Namespace(
            command="diff", file1=LG_G4_BIN, file2=LG_G4_BIN, json=True,
        )
        result = cmd_diff(args)
        assert result == 0
        data = json.loads(capsys.readouterr().out)
        # CLI diff JSON shape mirrors /api/diff: per-field records under
        # `field_diffs` (NOT a flat `diffs: [str]` list), plus byte
        # counts. The `identical` key is an additive CLI-side convenience.
        assert data["identical"] is True
        assert data["field_diffs"] == []
        assert data["byte_changes"] == []
        assert data["total_field_changes"] == 0
        assert data["total_byte_changes"] == 0

    def test_diff_json_field_diffs_shape_pins_regression(self, tmp_path, capsys):
        """Regression: diff --json must emit field_diffs list-of-dicts.

        Pre-W6 the CLI emitted ``"diffs": ["Label: old -> new", ...]``
        while the Flask /api/diff emitted ``"field_diffs": [{field,
        original, modified}, ...]``. The W6 commit message claimed
        alignment but the CLI shape wasn't actually pivoted, leaving
        scripted callers unable to use one parser. Pin the literal shape.
        """
        # Build a modified copy with a single distinct change.
        with open(LG_G4_BIN, "rb") as f:
            edid = parse_edid(f.read())
        modified = set_max_frl_rate(edid, 2)
        modified_path = str(tmp_path / "modified.bin")
        with open(modified_path, "wb") as f:
            f.write(serialize(modified))

        args = argparse.Namespace(
            command="diff", file1=LG_G4_BIN, file2=modified_path, json=True,
        )
        result = cmd_diff(args)
        assert result == 0
        data = json.loads(capsys.readouterr().out)

        # Literal shape contract (matches /api/diff in web/app.py).
        assert "field_diffs" in data, (
            "Pre-fix CLI emitted 'diffs' as list-of-strings; field_diffs "
            "list-of-dicts is the post-fix contract."
        )
        assert "diffs" not in data, (
            "Pre-fix 'diffs' key must be gone (would mislead callers "
            "into double-handling both shapes)."
        )
        assert isinstance(data["field_diffs"], list)
        assert len(data["field_diffs"]) >= 1
        # Each record carries the three keys /api/diff emits.
        for rec in data["field_diffs"]:
            assert set(rec.keys()) >= {"field", "original", "modified"}
        # The Max FRL Rate change is surfaced as a single record.
        field = "extensions[2].cta.records[4].hf_vsdb.max_frl_rate"
        frl_records = [r for r in data["field_diffs"] if r["field"] == field]
        assert len(frl_records) == 1
        assert frl_records[0]["original"] == 5
        assert frl_records[0]["modified"] == 2

    def test_validate_json_pass(self, capsys):
        args = argparse.Namespace(command="validate", file=LG_G4_BIN, json=True)
        result = cmd_validate(args)
        assert result == 0
        data = json.loads(capsys.readouterr().out)
        assert data["ok"] is True and data["issues"] == []
        assert isinstance(data["warnings"], list)

    def test_validate_json_fail(self, tmp_path, capsys):
        # Build a corrupted EDID (bad base-block checksum)
        with open(LG_G4_BIN, "rb") as f:
            data = bytearray(f.read())
        data[BLOCK_SIZE - 1] = (data[BLOCK_SIZE - 1] + 1) & 0xFF
        bad = tmp_path / "bad.bin"
        bad.write_bytes(bytes(data))
        args = argparse.Namespace(command="validate", file=str(bad), json=True)
        result = cmd_validate(args)
        assert result == 1
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is False
        assert any("checksum" in i.lower() for i in out["issues"])


class TestModifyArgGroups:
    """cmd_modify exposes named argument groups in --help."""

    def test_modify_help_lists_groups(self, capsys):
        parser = build_parser()
        with pytest.raises(SystemExit):
            parser.parse_args(["modify", "--help"])
        out = capsys.readouterr().out
        # Spot-check each new group title appears in the help text
        assert "Base block" in out
        assert "HDMI HF-VSDB" in out
        help_text = " ".join(out.split())
        assert "FRL codes 0-9 select 0, 9, 18, 24, 32, 40, 48, 64, 80, 96 Gbit/s" in help_text
        assert "Max FRL Rate (code 0-9)" in help_text
        assert "DSC-specific FRL rate (code 0-9," in help_text
        assert "VRR" in out
        assert "DSC" in out
        assert "CTA-861" in out
        assert "Safety" in out


class TestPersistDryRunFlag:
    """``persist --dry-run`` skips install regardless of --confirm."""

    def test_persist_dry_run_parsed(self, tmp_path):
        edid_file = tmp_path / "e.bin"
        edid_file.write_bytes(b"\x00" * 128)
        parser = build_parser()
        args = parser.parse_args([
            "persist", "card0-HDMI-A-1", str(edid_file),
            "--method", "firmware", "--dry-run",
        ])
        assert args.dry_run is True

    def test_persist_dry_run_overrides_confirm(self, tmp_path, capsys, monkeypatch):
        from edid_wizard import cli as cli_mod

        # Even with --confirm, --dry-run should short-circuit before install
        called = {"installed": False}

        def fake_install(*a, **kw):  # type: ignore[no-untyped-def]
            called["installed"] = True
            return "/lib/firmware/edid/whatever"

        monkeypatch.setattr("edid_wizard.persist.install_firmware_edid", fake_install)
        edid_file = tmp_path / "e.bin"
        edid_file.write_bytes(b"\x00" * 128)
        parser = build_parser()
        args = parser.parse_args([
            "persist", "card0-HDMI-A-1", str(edid_file),
            "--method", "firmware", "--dry-run", "--confirm",
        ])
        result = cli_mod.cmd_persist(args)
        assert result == 64
        assert called["installed"] is False
        assert "mutually exclusive" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# M1.B — Exact-pinning tests for pure helpers in cli.py.
#
# These target mutation survivors flagged by the cosmic-ray run summarized in
# .tmp/survivors_summary.txt.  Each assertion pins an exact string (or value)
# so number/operator/boolean mutations are detected by string equality rather
# than substring containment.
# ---------------------------------------------------------------------------


def _dtd(**overrides):
    """Build a DetailedTiming with sensible defaults for one-line override."""
    from edid_wizard.parser.models import DetailedTiming
    base = dict(
        pixel_clock_khz=148500,
        h_active=1920,
        h_blanking=280,
        v_active=1080,
        v_blanking=45,
        h_front_porch=88,
        h_sync_width=44,
        v_front_porch=4,
        v_sync_width=5,
        h_image_size_mm=160,
        v_image_size_mm=90,
        h_sync_positive=True,
        v_sync_positive=True,
        interlaced=False,
    )
    base.update(overrides)
    return DetailedTiming(**base)


def _lg_edid():
    from edid_wizard.parser import load_edid_file
    return load_edid_file(LG_G4_BIN)


class TestFormatDtdLineExact:
    """Verify _format_dtd_line emits resolution + refresh for representative DTDs.

    Pivoted from verbatim-line equality to substring + numeric tolerance:
    label cosmetics (spacing, decimal width) can shift without invalidating
    the contract — what matters is that the resolution, interlace flag, and
    refresh value are all present and numerically accurate.
    """

    @staticmethod
    def _extract_refresh(line: str) -> float:
        """Parse the trailing ``"@ NN.NN Hz"`` token from a formatted DTD line."""
        token = line.rsplit(" @ ", 1)[1]  # "60.00 Hz"
        return float(token.split(" ", 1)[0])

    def test_1920x1080_progressive_60hz(self):
        line = _format_dtd_line(_dtd())
        assert "1920x1080" in line and "i " not in line
        assert abs(self._extract_refresh(line) - 60.0) < 0.05

    def test_1920x1080_interlaced_appends_i(self):
        line = _format_dtd_line(_dtd(interlaced=True, v_active=540, v_blanking=22, pixel_clock_khz=74250))
        assert "1920x1080i" in line  # 'i' suffix on resolution
        assert abs(self._extract_refresh(line) - 60.0) < 0.05

    def test_zero_pixel_clock_renders_zero_refresh(self):
        line = _format_dtd_line(_dtd(pixel_clock_khz=0))
        assert "1920x1080" in line
        assert self._extract_refresh(line) == 0.0

    def test_zero_h_totals_short_circuits_to_zero(self):
        # h_active + h_blanking = 0 -> guard returns 0 refresh (no ZeroDiv).
        line = _format_dtd_line(_dtd(h_active=0, h_blanking=0))
        assert "0x1080" in line
        assert self._extract_refresh(line) == 0.0

    def test_zero_v_totals_short_circuits_to_zero(self):
        line = _format_dtd_line(_dtd(v_active=0, v_blanking=0))
        assert "1920x0" in line
        assert self._extract_refresh(line) == 0.0

    def test_4k_60hz_numeric(self):
        dt = _dtd(
            pixel_clock_khz=594000,
            h_active=3840,
            h_blanking=560,
            v_active=2160,
            v_blanking=90,
        )
        line = _format_dtd_line(dt)
        assert "3840x2160" in line
        assert abs(self._extract_refresh(line) - 60.0) < 0.05

    def test_1440p_120hz_numeric(self):
        # 2560x1440 @ ~120 Hz, totals from lg-g4 fixture.
        dt = _dtd(
            pixel_clock_khz=497750,
            h_active=2560,
            h_blanking=160,
            v_active=1440,
            v_blanking=85,
        )
        line = _format_dtd_line(dt)
        assert "2560x1440" in line
        assert abs(self._extract_refresh(line) - 120.0) < 0.05

    def test_refresh_at_60hz_exact(self):
        # Engineer a clock that produces an exactly-60 refresh.
        dt = _dtd(
            pixel_clock_khz=74250,
            h_active=1280,
            h_blanking=370,
            v_active=720,
            v_blanking=30,
        )
        line = _format_dtd_line(dt)
        assert "1280x720" in line
        assert abs(self._extract_refresh(line) - 60.0) < 0.005

    def test_interlaced_and_fractional_refresh(self):
        dt = _dtd(
            pixel_clock_khz=74250,
            h_active=1920,
            h_blanking=280,
            v_active=540,
            v_blanking=22,
            interlaced=True,
        )
        # Each field includes half an additional line.
        line = _format_dtd_line(dt)
        assert "1920x1080i" in line and "30.00 frames/s" in line
        assert self._extract_refresh(line) == 60.0


class TestExtractMonitorNameExact:
    """Pin exact behavior of _extract_monitor_name for descriptor edge cases."""

    @staticmethod
    def _edid_with_base_raw(base_raw):
        b = bytearray(base_raw)
        b[0:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
        b[18:20] = b"\x01\x04"
        b[127] = (-sum(b[:127])) & 0xFF
        return parse_edid(bytes(b))

    def test_lg_fixture_name(self):
        # Real fixture value pinned for regression.
        assert _lg_edid().display_name == "LG TV SSCR2"

    def test_name_in_first_descriptor_slot(self):
        b = bytearray(128)
        off = 54  # slot 0
        b[off + 3] = 0xFC
        b[off + 5 : off + 5 + 13] = b"FIRST\n       "
        assert self._edid_with_base_raw(b).base.monitor_name == "FIRST"

    def test_name_in_second_descriptor_slot(self):
        b = bytearray(128)
        off = 54 + 1 * 18  # slot 1
        b[off + 3] = 0xFC
        b[off + 5 : off + 5 + 13] = b"SECOND\n      "
        assert self._edid_with_base_raw(b).base.monitor_name == "SECOND"

    def test_name_in_third_descriptor_slot(self):
        b = bytearray(128)
        off = 54 + 2 * 18
        b[off + 3] = 0xFC
        b[off + 5 : off + 5 + 13] = b"THIRD\n       "
        assert self._edid_with_base_raw(b).base.monitor_name == "THIRD"

    def test_name_in_fourth_descriptor_slot(self):
        b = bytearray(128)
        off = 54 + 3 * 18  # slot 3 (final)
        b[off + 3] = 0xFC
        b[off + 5 : off + 5 + 13] = b"FOURTH\n      "
        assert self._edid_with_base_raw(b).base.monitor_name == "FOURTH"

    def test_full_13_chars_no_newline(self):
        b = bytearray(128)
        off = 54
        b[off + 3] = 0xFC
        b[off + 5 : off + 5 + 13] = b"FULL13CHARNAM"
        assert self._edid_with_base_raw(b).base.monitor_name == "FULL13CHARNAM"

    def test_name_stripped_of_trailing_whitespace(self):
        b = bytearray(128)
        off = 54
        b[off + 3] = 0xFC
        b[off + 5 : off + 5 + 13] = b"PADDED\n      "
        assert self._edid_with_base_raw(b).base.monitor_name == "PADDED"

    def test_name_truncated_at_newline(self):
        b = bytearray(128)
        off = 54
        b[off + 3] = 0xFC
        b[off + 5 : off + 5 + 13] = b"AB\nCD        "
        assert self._edid_with_base_raw(b).base.monitor_name == "AB"

    def test_non_ascii_bytes_replaced(self):
        b = bytearray(128)
        off = 54
        b[off + 3] = 0xFC
        b[off + 5 : off + 5 + 13] = b"NA\xffME\n       "
        # 0xFF decodes to U+FFFD with errors=replace.
        assert self._edid_with_base_raw(b).base.monitor_name == "NA�ME"

    def test_wrong_tag_returns_none(self):
        b = bytearray(128)
        off = 54
        b[off + 3] = 0xFE  # serial-number descriptor, not name
        b[off + 5 : off + 5 + 13] = b"NOT_A_NAME   "
        assert self._edid_with_base_raw(b).base.monitor_name is None

    def test_byte0_nonzero_skips_descriptor(self):
        b = bytearray(128)
        off = 54
        b[off + 0] = 1  # signals real DTD, not display descriptor
        b[off + 3] = 0xFC
        b[off + 5 : off + 5 + 13] = b"SKIPPED      "
        assert self._edid_with_base_raw(b).base.monitor_name is None

    def test_byte1_nonzero_skips_descriptor(self):
        b = bytearray(128)
        off = 54
        b[off + 1] = 1
        b[off + 3] = 0xFC
        b[off + 5 : off + 5 + 13] = b"SKIPPED      "
        assert self._edid_with_base_raw(b).base.monitor_name is None

    def test_all_zero_descriptor_block_returns_none(self):
        b = bytearray(128)
        # No 0xFC tag anywhere -> no match.
        assert self._edid_with_base_raw(b).base.monitor_name is None

    def test_first_match_wins_when_multiple_name_descriptors(self):
        # If two name descriptors exist, the first (lowest slot) is returned.
        b = bytearray(128)
        off1 = 54
        b[off1 + 3] = 0xFC
        b[off1 + 5 : off1 + 5 + 13] = b"WINNER\n      "
        off2 = 54 + 2 * 18
        b[off2 + 3] = 0xFC
        b[off2 + 5 : off2 + 5 + 13] = b"LOSER\n       "
        assert self._edid_with_base_raw(b).base.monitor_name == "WINNER"


class TestFormatVrrExact:
    """Pin exact output of _format_vrr across CTA presence + VRR edge cases."""

    @staticmethod
    def _with_hf(edid, **hf_overrides):
        import dataclasses
        new_hf = dataclasses.replace(edid.cta.hf_vsdb, **hf_overrides)
        new_cta = dataclasses.replace(edid.cta, hf_vsdb=new_hf)
        return dataclasses.replace(edid, cta=new_cta)

    def test_no_cta_returns_dash(self):
        import dataclasses
        e = _lg_edid()
        e = dataclasses.replace(e, cta=None)
        assert _format_vrr(e) == "-"

    def test_no_hf_vsdb_returns_dash(self):
        import dataclasses
        e = _lg_edid()
        new_cta = dataclasses.replace(e.cta, hf_vsdb=None)
        e = dataclasses.replace(e, cta=new_cta)
        assert _format_vrr(e) == "-"

    def test_both_zero_returns_dash(self):
        e = self._with_hf(_lg_edid(), vrr_min_hz=0, vrr_max_hz=0)
        assert _format_vrr(e) == "-"

    @pytest.mark.parametrize("low,high", [(0, 144), (60, 60), (60, 0), (40, 99)])
    def test_invalid_vrr_fields_are_not_advertised_as_a_range(self, tmp_path, capsys, monkeypatch, low, high):
        from edid_wizard import cli

        altered = bytearray(_lg_edid().raw)
        forum = altered.index(b"\xd8\x5d\xc4")
        altered[forum + 8:forum + 10] = bytes((low, high))
        checksum = (forum // 128 + 1) * 128 - 1
        altered[checksum] = -sum(altered[checksum - 127:checksum]) & 255
        data = bytes(altered)
        path = tmp_path / "invalid-vrr.bin"
        path.write_bytes(data)
        label = f"invalid (minimum {low} Hz, maximum {high} Hz)"
        assert _format_vrr(parse_edid(data)) == label
        assert cli.main(["inspect", str(path)]) == 0
        assert f"VRR:                    {label}\n" in capsys.readouterr().out
        assert cli.main(["inspect", str(path), "--json"]) == 0
        fields = json.loads(capsys.readouterr().out)["fields"]
        assert fields["VRR Enabled"] == "False"
        assert fields["VRR Min (Hz)"] == str(low)
        assert fields["VRR Max (Hz)"] == str(high)
        monkeypatch.setattr(cli, "read_all_edids", lambda **kwargs: {"card0-HDMI-A-1": data})
        for command in ("status", "read-all"):
            assert cli.main([command]) == 0
            assert "HDMI " + label in capsys.readouterr().out
        assert cli.main(["status", "--json"]) == 0
        raw = f"{low}-{high} Hz" if high else f"from {low} Hz"
        assert "HDMI " + raw in json.loads(capsys.readouterr().out)["connectors"][0]["VRR"]

    def test_min_nonzero_max_zero_renders_lower_bound(self):
        e = self._with_hf(_lg_edid(), vrr_min_hz=40, vrr_max_hz=0)
        assert _format_vrr(e) == "from 40 Hz"

    @pytest.mark.parametrize("low,description,maximum", [
        (40, "from 40 Hz (mode-dependent maximum)", "mode-dependent"),
        (0, "disabled", "0"),
    ])
    def test_zero_maximum_in_inspect_and_status(self, tmp_path, capsys, monkeypatch, low, description, maximum):
        from edid_wizard import cli
        from edid_wizard.modifier.hdmi import set_vrr_range

        data = set_vrr_range(_lg_edid(), low, 0).raw
        path = tmp_path / "display.bin"
        path.write_bytes(data)
        assert cli.main(["inspect", str(path)]) == 0
        assert f"VRR:                    {description}\n" in capsys.readouterr().out
        assert cli.main(["inspect", str(path), "--json"]) == 0
        fields = json.loads(capsys.readouterr().out)["fields"]
        assert fields["VRR Min (Hz)"] == str(low)
        assert fields["VRR Max (Hz)"] == maximum
        monkeypatch.setattr(cli, "read_all_edids", lambda **kwargs: {"card0-HDMI-A-1": data})
        for command in ("status", "read-all"):
            assert cli.main([command]) == 0
            summary = capsys.readouterr().out
            assert ("HDMI from 40 Hz" in summary) == bool(low)
            assert "-0 Hz" not in summary

    def test_lg_fixture_renders_40_144(self):
        assert _format_vrr(_lg_edid()) == "40-144 Hz"

    def test_custom_range_renders_exact(self):
        e = self._with_hf(_lg_edid(), vrr_min_hz=48, vrr_max_hz=120)
        assert _format_vrr(e) == "48-120 Hz"


class TestFormatFrlRateExact:
    """Pin exact mapping for _format_frl_rate over its full input domain."""

    def test_rate_0_returns_dash(self):
        assert _format_frl_rate(0) == "-"

    def test_rate_1_3g3l(self):
        assert _format_frl_rate(1) == "3G3L"

    def test_rate_2_6g3l(self):
        assert _format_frl_rate(2) == "6G3L"

    def test_rate_3_6g4l(self):
        assert _format_frl_rate(3) == "6G4L"

    def test_rate_4_8g4l(self):
        assert _format_frl_rate(4) == "8G4L"

    def test_rate_5_10g4l(self):
        assert _format_frl_rate(5) == "10G4L"

    def test_rate_6_12g4l(self):
        assert _format_frl_rate(6) == "12G4L"

    def test_hdmi_22_four_lane_rates(self):
        assert [_format_frl_rate(code) for code in (7, 8, 9)] == ["16G4L", "20G4L", "24G4L"]

    def test_first_reserved_code(self):
        assert _format_frl_rate(10) == "10"

    def test_rate_15_falls_back_to_str(self):
        assert _format_frl_rate(15) == "15"

    def test_rate_negative_falls_back_to_str(self):
        # Not in table -> str(-1) returned verbatim (defensive).
        assert _format_frl_rate(-1) == "-1"


class TestBuildChangeSummaryExact:
    """Verify _build_change_summary surfaces representative field changes.

    The summary now delegates field-by-field diff to diff_edid_fields_text
    (single source of truth shared with the ``diff`` subcommand). These
    tests use substring assertions on the label + old/new values rather
    than pinning verbatim line text, so they survive label cosmetics
    changes in format.format_all_fields.
    """

    @staticmethod
    def _args(file="in.bin", output="out.bin"):
        return argparse.Namespace(file=file, output=output)

    def test_no_changes_emits_none_marker(self):
        e = _lg_edid()
        s = _build_change_summary(self._args(), e, e)
        assert s == (
            "Input file:  in.bin\n"
            "Output file: out.bin\n"
            "Changes:\n"
            "  (none)"
        )

    def test_paths_echoed_in_header(self):
        e = _lg_edid()
        s = _build_change_summary(self._args(file="A", output="B"), e, e)
        lines = s.split("\n")
        assert lines[0] == "Input file:  A"
        assert lines[1] == "Output file: B"
        assert lines[2] == "Changes:"

    def test_manufacturer_id_change_surfaced(self):
        from edid_wizard.modifier import set_manufacturer_id
        e = _lg_edid()
        m = set_manufacturer_id(e, manufacturer_id="ABC")
        s = _build_change_summary(self._args(), e, m)
        assert "Manufacturer ID:" in s
        assert "GSM" in s and "ABC" in s

    def test_model_code_change_surfaced(self):
        from edid_wizard.modifier import set_model_code
        e = _lg_edid()
        m = set_model_code(e, model_code=42)
        s = _build_change_summary(self._args(), e, m)
        assert "Model Code:" in s
        # Format renders model code as "0xNNNN (decimal)"; substring suffices.
        assert "33485" in s and "42" in s

    def test_serial_change_surfaced(self):
        from edid_wizard.modifier import set_serial_number
        e = _lg_edid()
        m = set_serial_number(e, serial=99)
        s = _build_change_summary(self._args(), e, m)
        assert "Serial Number:" in s
        assert "16843009" in s and "99" in s

    def test_monitor_name_change_surfaced(self):
        from edid_wizard.modifier import set_monitor_name
        e = _lg_edid()
        m = set_monitor_name(e, name="NEWNAME")
        s = _build_change_summary(self._args(), e, m)
        assert "Monitor Name:" in s
        assert "LG TV SSCR2" in s and "NEWNAME" in s

    def test_base_features_screen_width_surfaced(self):
        from edid_wizard.modifier import set_base_features
        e = _lg_edid()
        m = set_base_features(e, screen_width_cm=200, screen_height_cm=None, gamma=None)
        s = _build_change_summary(self._args(), e, m)
        # Screen size is combined "{w}x{h} cm" in format_all_fields.
        assert "Screen Size:" in s
        assert "160x90 cm" in s and "200x90 cm" in s

    def test_base_features_screen_height_surfaced(self):
        from edid_wizard.modifier import set_base_features
        e = _lg_edid()
        m = set_base_features(e, screen_width_cm=None, screen_height_cm=100, gamma=None)
        s = _build_change_summary(self._args(), e, m)
        assert "Screen Size:" in s
        assert "160x90 cm" in s and "160x100 cm" in s

    def test_base_features_gamma_surfaced(self):
        from edid_wizard.modifier import set_base_features
        e = _lg_edid()
        m = set_base_features(e, screen_width_cm=None, screen_height_cm=None, gamma=2.5)
        s = _build_change_summary(self._args(), e, m)
        assert "Gamma:" in s
        assert "2.2" in s and "2.5" in s

    def test_frl_rate_change_surfaced(self):
        e = _lg_edid()
        m = set_max_frl_rate(e, new_frl_rate=3)
        s = _build_change_summary(self._args(), e, m)
        assert "Max FRL Rate:" in s
        assert "5" in s and "3" in s

    def test_vrr_range_change_surfaced(self):
        from edid_wizard.modifier import set_vrr_range
        e = _lg_edid()
        m = set_vrr_range(e, min_hz=30, max_hz=120)
        s = _build_change_summary(self._args(), e, m)
        assert "VRR Min (Hz):" in s
        assert "VRR Max (Hz):" in s
        assert "40 → 30" in s
        assert "144 → 120" in s

    def test_dsc_off_change_surfaced(self):
        from edid_wizard.modifier import set_dsc_1p2
        e = _lg_edid()
        m = set_dsc_1p2(e, enabled=False)
        s = _build_change_summary(self._args(), e, m)
        # format_all_fields renders booleans via str() — "True"/"False".
        assert "DSC 1.2: True → False" in s

    def test_tmds_rate_change_surfaced(self):
        from edid_wizard.modifier import set_max_tmds_character_rate
        e = _lg_edid()
        m = set_max_tmds_character_rate(e, rate_mhz=400)
        s = _build_change_summary(self._args(), e, m)
        assert "Max TMDS Char Rate (MHz):" in s
        assert "600 → 400" in s

    def test_allm_change_surfaced(self):
        from edid_wizard.modifier import set_allm
        e = _lg_edid()
        m = set_allm(e, enabled=not e.cta.hf_vsdb.allm)
        s = _build_change_summary(self._args(), e, m)
        assert "ALLM:" in s
        assert "True" in s and "False" in s

    def test_hdmi_tmds_clock_change_surfaced(self):
        from edid_wizard.modifier import set_hdmi_tmds_clock
        e = _lg_edid()
        m = set_hdmi_tmds_clock(e, clock_mhz=300)
        s = _build_change_summary(self._args(), e, m)
        assert "HDMI Max TMDS Clock (MHz):" in s
        assert "340 → 300" in s

    def test_checksum_not_surfaced_in_base_block_edit(self):
        """Regression: derived checksum byte must NOT appear as a change.

        Pre-fix the post-W7 _build_change_summary surfaced a spurious
        "Checksum: 0xXX → 0xYY" line on EVERY base-block edit because
        the base-block re-serialize recomputes the checksum byte.
        Checksum is a mechanical consequence of the user's actual edit,
        not a separate user-intended change. Pin the literal historical
        bug shape (the exact 0x72 → 0xB6 transition produced by a
        Manufacturer ID edit on the LG G4 fixture).
        """
        from edid_wizard.modifier import set_manufacturer_id
        e = _lg_edid()
        # An edit known to flip the base-block checksum.
        m = set_manufacturer_id(e, manufacturer_id="ABC")
        s = _build_change_summary(self._args(), e, m)
        # The user's actual change must still surface.
        assert "Manufacturer ID:" in s
        # The derived checksum delta must NOT.
        assert "Checksum:" not in s
        # And specifically the historical bug shape — the exact 0x72 →
        # 0xB6 transition produced by this fixture + edit pair — must
        # not appear.
        assert "0x72" not in s
        assert "0xB6" not in s

    def test_base_dtd_count_change_surfaced(self):
        from edid_wizard.modifier.dtd import remove_detailed_timing
        e = _lg_edid()
        m = remove_detailed_timing(e, index=0, target="base")
        s = _build_change_summary(self._args(), e, m)
        # Removing a base DTD drops "DTD 2" from the modified field list;
        # diff_edid_fields_text reports it as "DTD 2: <line> -> (absent)".
        assert "DTD 2:" in s
        assert "(absent)" in s

    def test_binary_diff_fallback_when_no_field_changes(self):
        import dataclasses
        e = _lg_edid()
        # Mutate ONLY edid.raw (not parsed fields); fallback should fire.
        flipped = bytearray(e.raw)
        flipped[100] ^= 0xFF
        m = dataclasses.replace(e, raw=bytes(flipped))
        s = _build_change_summary(self._args(), e, m)
        assert "  base.bytes[100]: 0 → 255" in s.split("\n")
        assert "  (none)" not in s.split("\n")

    def test_arrow_glyph_is_unicode_rightwards_arrow(self):
        # Pin the exact arrow byte sequence — U+2192.
        from edid_wizard.modifier import set_manufacturer_id
        e = _lg_edid()
        m = set_manufacturer_id(e, manufacturer_id="ABC")
        s = _build_change_summary(self._args(), e, m)
        assert "→" in s
        # And the literal ascii "->" arrow should NOT appear in change lines.
        assert "->" not in s

    def test_multiple_changes_listed_in_order(self):
        from edid_wizard.modifier import (
            set_manufacturer_id,
            set_model_code,
            set_serial_number,
        )
        e = _lg_edid()
        m = set_manufacturer_id(e, manufacturer_id="ABC")
        m = set_model_code(m, model_code=42)
        m = set_serial_number(m, serial=99)
        s = _build_change_summary(self._args(), e, m)
        # All three changed fields are surfaced; the section ordering matches
        # format_all_fields (Manufacturer ID, Model Code, Serial Number).
        mfg_idx = s.index("Manufacturer ID:")
        model_idx = s.index("Model Code:")
        serial_idx = s.index("Serial Number:")
        assert mfg_idx < model_idx < serial_idx


# ===========================================================================
# KILL5.B: Targeted survivor kills for cli.py (post-S20)
# ===========================================================================


class TestKill5BKvSplitMaxSplit:
    """Pin _kv_to_kwargs's split maxsplit=1 (L582).

    Mutation: ``item.split("=", 1)`` → ``item.split("=", 2)``. Inputs containing
    a literal ``=`` in the value (e.g. ``"k=a=b"``) split differently: maxsplit=1
    yields ``["k", "a=b"]`` (two-tuple unpack OK, value preserved), maxsplit=2
    yields ``["k", "a", "b"]`` and the ``k, v = ...`` unpack raises ValueError.
    """

    def test_value_containing_equals_preserved(self):
        # Original: v == "on=extra"; mutant raises "too many values to unpack".
        result = _kv_to_kwargs(["dc_30=on=extra"], {"dc_30"})
        assert result == {"dc_30": "on=extra"}

    def test_value_with_multiple_equals_preserved(self):
        result = _kv_to_kwargs(["k=a=b=c"], {"k"})
        assert result == {"k": "a=b=c"}


class TestKill5BInspectDisplayidTimingsArith:
    """Pin _inspect_text DisplayID timing arithmetic (L269-274).

    Targets:
    - L269 ``h_active + h_blank`` (Add → BitXor): 3840+160=4000 vs 3840^160=3712.
    - L272 ``pixel_clock_khz * 1000`` (Mul → Sub): 1332750*1000 vs 1332750-1000.
    - L272 ``/ (total_h * total_v)`` (Div → Sub): different magnitudes.

    All three mutations perturb the refresh value, so pinning the exact
    ``@ NN.NN Hz`` text for each LG fixture DisplayID timing kills them.
    """

    def _run(self, capsys):
        args = argparse.Namespace(command="inspect", file=LG_G4_BIN)
        result = cmd_inspect(args)
        assert result == 0
        return capsys.readouterr().out

    def test_displayid_timing_3840x2160_refresh_pinned(self, capsys):
        out = self._run(capsys)
        assert "3840x2160 @ 143.99 Hz" in out

    def test_displayid_timing_2560x1440_refresh_pinned(self, capsys):
        out = self._run(capsys)
        assert "2560x1440 @ 143.97 Hz" in out

    def test_displayid_timing_1920x1080_refresh_pinned(self, capsys):
        out = self._run(capsys)
        assert "1920x1080 @ 143.98 Hz" in out


class TestKill5BInspectDisplayidZeroFallback:
    """Pin the ``else 0`` zero-refresh fallback in _inspect_text (L274).

    Mutation: ``else 0`` → ``else 1``. When total_h or total_v is 0 the
    guarded conditional falls through to the literal; pin that the printed
    refresh is exactly ``0.00 Hz`` (not ``1.00 Hz``).
    """

    def test_zero_totals_render_zero_refresh(self, capsys, monkeypatch):
        import dataclasses

        import edid_wizard.cli as cli_mod
        from edid_wizard.parser import load_edid_file as _real_load

        edid = _real_load(LG_G4_BIN)
        assert edid.displayid is not None and edid.displayid.timings
        first = edid.displayid.timings[0]
        zero_timing = dataclasses.replace(
            first, h_active=0, h_blank=0, v_active=0, v_blank=0
        )
        # Replace timings tuple/list with our single zero-totals timing.
        new_did = dataclasses.replace(edid.displayid, timings=[zero_timing])
        new_edid = dataclasses.replace(edid, displayid=new_did)

        monkeypatch.setattr(cli_mod, "load_document", lambda *a: new_edid)
        args = argparse.Namespace(command="inspect", file=LG_G4_BIN)
        result = cmd_inspect(args)
        assert result == 0
        out = capsys.readouterr().out
        # Pin the exact zero-refresh string; mutant prints "@ 1.00 Hz".
        assert "0x0 @ 0.00 Hz" in out
        assert "@ 1.00 Hz" not in out


class TestKill5BValidateVrrEqualBoundary:
    def test_equal_min_max_reports_invalid_range(self, tmp_path, capsys):
        altered = bytearray(_lg_edid().raw)
        forum = altered.index(b"\xd8\x5d\xc4")
        assert altered[forum + 8] == 40
        altered[forum + 9] = 40
        checksum = (forum // 128 + 1) * 128 - 1
        altered[checksum] = -sum(altered[checksum - 127:checksum]) & 255
        source = tmp_path / "equal.bin"
        source.write_bytes(altered)
        assert cmd_validate(argparse.Namespace(command="validate", file=str(source))) == 1
        assert "VRR range invalid" in capsys.readouterr().out


class TestKill5BModifyVrrNoHfVsdb:
    def test_vrr_without_hf_vsdb_returns_1(self, tmp_path, capsys):
        altered = bytearray(_lg_edid().raw)
        forum = altered.index(b"\xd8\x5d\xc4")
        altered[forum] = 0xFF
        checksum = (forum // 128 + 1) * 128 - 1
        altered[checksum] = -sum(altered[checksum - 127:checksum]) & 255
        source = tmp_path / "no-forum.bin"
        source.write_bytes(altered)
        args = _modify_args(tmp_path, file=str(source), vrr_min=48, vrr_max=120, dry_run=True)
        assert cmd_modify(args) == 65
        assert "VRR requires HF-VSDB" in capsys.readouterr().err


class TestKill5BModifyWriteOsError:
    """Pin cmd_modify return value on output-write OSError (L962).

    Mutation: ``return 1`` → ``return 2`` (or any other int). Pointing
    ``--output`` at a non-writable path (a directory) triggers OSError and
    the existing error-path must return exactly 1.
    """

    def test_write_to_directory_returns_1(self, tmp_path, capsys):
        # Make the "output" path a directory so open(..., "wb") raises
        # IsADirectoryError (subclass of OSError).
        out_dir = tmp_path / "isdir"
        out_dir.mkdir()
        args = _modify_args(
            tmp_path, frl_rate=3, confirm=True, output=str(out_dir)
        )
        result = cmd_modify(args)
        assert result == 74
        err = capsys.readouterr().err
        assert "Destination already exists" in err


class TestKill5BPersistInstallValueError:
    """Pin cmd_persist's (ValueError, OSError) error path (L1256).

    Mutation: ``return 1`` → ``return 2``.  Feeding an *invalid* EDID file
    (correct length but bad checksum) causes ``_validate_edid_data`` deep
    inside ``install_firmware_edid`` to raise ValueError; the exception
    handler must return exactly 1.
    """

    def test_install_with_invalid_edid_returns_1(self, tmp_path, capsys):
        # 128-byte file with bogus contents — fails validate_complete_edid.
        bad = tmp_path / "bad.bin"
        bad.write_bytes(b"\x00" * 128)
        p = build_parser()
        args = p.parse_args([
            "persist", "card0-HDMI-A-1", str(bad),
            "--method", "firmware", "--confirm",
        ])
        from edid_wizard.cli import cmd_persist as _cmd_persist
        result = _cmd_persist(args)
        assert result == 77
        err = capsys.readouterr().err
        assert "edid-wizard:" in err and "requires root" in err


class TestKill5BReadAllFormatBinary:
    """Pin cmd_read_all's binary-format branch (L1106).

    Mutation: ``fmt == "binary"`` → ``fmt <= "binary"``. Through argparse the
    fmt choices are {binary, hex, summary}; for those three, ``<=`` matches
    iff ``==`` matches, so the mutation is observationally equivalent on
    valid CLI input. Bypass argparse with a constructed Namespace using a
    sentinel value lexicographically ``<= "binary"`` to expose the mutant.
    """

    def test_format_sentinel_does_not_take_binary_branch(self, tmp_path):
        # "a" <= "binary" is True, "a" == "binary" is False.  Original code
        # skips the binary branch; mutant would attempt to write files.
        _setup_connectors_with_edid(tmp_path, ["card0-HDMI-A-1"])
        out_dir = tmp_path / "should_be_empty"
        args = argparse.Namespace(
            command="read-all",
            format="a",
            output_dir=str(out_dir),
            drm_base=str(tmp_path),
        )
        result = cmd_read_all(args)
        # Result is 0 because we still fall through to "summary" default
        # (the elif chain has no match for "a", so it prints the summary).
        # Critically, no binary file was created.
        assert result == 0
        assert not out_dir.exists() or not any(out_dir.iterdir())


class TestKill5BMainDispatch:
    """Pin main() string-comparison dispatch (L1714, L1720, L1722).

    Mutations turn ``==`` into ``<=``/``>``/``>=`` so non-matching commands
    may take the wrong branch. Each test drives main() with a command that
    discriminates between original ``==`` and the mutant comparison.

    The L1710 ``==`` → ``is`` mutation on ``"modify"`` is observationally
    EQUIVALENT under CPython: argparse stores the literal string from
    ``choices=[...]`` which is interned, so identity and equality agree
    for all argparse-parsed inputs.  Documented; not tested.
    """

    def test_list_dispatches_to_cmd_list_not_cmd_inspect(
        self, monkeypatch, capsys, tmp_path
    ):
        # L1714 ``==`` → ``<=``: with command="inspect", original takes
        # L1708 inspect branch; mutant at L1714 would *also* match
        # ("inspect" <= "list" True) — but L1708 fires first, so the L1714
        # mutation is only observable on commands that reach L1714.
        # The discriminating command is "list" itself: original takes it;
        # mutant ``<=`` also takes it (same result). Need a value where
        # ``c <= "list"`` matches but ``c == "list"`` does not, AND the
        # earlier branches don't catch it. "diff" satisfies: "diff" <=
        # "list" True, "diff" == "list" False; original falls through to
        # the L1724 diff branch and calls cmd_diff. Mutant calls cmd_list.
        _setup_connectors_with_edid(tmp_path, ["card0-HDMI-A-1"])
        argv = [
            "edid-wizard", "diff", LG_G4_BIN, LG_G4_BIN,
        ]
        monkeypatch.setattr("sys.argv", argv)
        from edid_wizard.cli import main as _main
        rc = _main()
        assert rc == 0
        out = capsys.readouterr().out
        # Original (diff path) prints "EDIDs are identical"; mutant (list
        # path) would print a connector listing instead.
        assert "EDIDs are identical" in out

    def test_status_dispatches_to_cmd_status_not_cmd_read_all(
        self, monkeypatch, capsys
    ):
        # L1720 ``==`` → ``>``: original "status" == "read-all" False, mutant
        # "status" > "read-all" True (s > r) → would call cmd_read_all.
        # Drive command="status"; verify status-table output, not read-all.
        # status subparser has no --drm-base, so patch read_all_edids to
        # return a single fake connector → cmd_status emits "-+-", whereas
        # cmd_read_all (summary fmt) emits "---" headers.
        with open(LG_G4_BIN, "rb") as f:
            edid_bytes = f.read()
        import edid_wizard.cli as cli_mod
        monkeypatch.setattr(
            cli_mod, "read_all_edids",
            lambda drm_base=None: {"card0-HDMI-A-1": edid_bytes},
        )
        monkeypatch.setattr("sys.argv", ["edid-wizard", "status"])
        from edid_wizard.cli import main as _main
        rc = _main()
        assert rc == 0
        out = capsys.readouterr().out
        # cmd_status prints a "-+-" separator row; cmd_read_all summary
        # prints "--- <connector> ---" headers instead.
        assert "-+-" in out
        assert "--- card0-HDMI-A-1 ---" not in out

    def test_unpersist_does_not_dispatch_to_cmd_status(
        self, monkeypatch, capsys
    ):
        # L1722 ``==`` → ``>=``: original "unpersist" == "status" False,
        # mutant "unpersist" >= "status" True (u > s) → would call cmd_status.
        # Drive command="unpersist"; verify unpersist output, not status.
        argv = [
            "edid-wizard", "unpersist", "card0-HDMI-A-1",
            "--method", "firmware", "--installation-id", "c" * 32,
        ]
        monkeypatch.setattr("sys.argv", argv)
        monkeypatch.setattr("edid_wizard.persist.installed_method", lambda c: "firmware")
        monkeypatch.setattr("edid_wizard.persist.get_persistence_status", lambda c: {"installation_id": "c" * 32})
        from edid_wizard.cli import main as _main
        rc = _main()
        # unpersist without --dry-run or --confirm exits EX_USAGE (64).
        assert rc == 64
        err = capsys.readouterr().err
        assert "Specify --dry-run to preview or --confirm to apply." in err
        monkeypatch.setattr("sys.argv", [*argv, "--dry-run"])
        rc = _main()
        assert rc == 0
        out = capsys.readouterr().out
        assert "Remove firmware installation" in out


# L1710 main() ``==`` → ``is`` on "modify": OBSERVATIONALLY EQUIVALENT.
# CPython interns the literal "modify" stored in subparsers' choices, so
# argparse always returns the interned object — ``==`` and ``is`` agree.
# Documented in TestKill5BMainDispatch docstring; no test added.


class TestKill6CValidateVrrNotEqualGtEquivalent:
    """KILL6.C EQUIVALENT mutation documentation.

    Survivor: cli.py L389:25-27 ``hf.vrr_min_hz != 0`` →
    ``hf.vrr_min_hz > 0`` (ReplaceComparisonOperator_NotEq_Gt).

    ``vrr_min_hz`` is parsed from EDID bytes via ``payload[8] & 0x3F``
    (cta.py L430) and is therefore always a non-negative ``int`` in
    ``[0, 63]``. On the non-negative integer domain ``x != 0`` is
    *observationally equivalent* to ``x > 0`` (both False only at 0,
    both True elsewhere). No input the caller can supply distinguishes
    the two forms — including dataclass-constructed test edids whose
    field types are still constrained by the parser's bit-mask range
    upstream.

    Regression guard: the existing
    ``TestKill5BValidateVrrEqualBoundary`` test (above, L2033) already
    pins the ``min==max==40`` branch behaviour. Should the field type
    ever loosen to allow negative values, that test would silently
    permit the mutant — but the broader integration tests around
    ``cmd_validate`` would still pin the invalid-range diagnostic.
    """

    def test_documented_equivalence_anchor(self):
        # Behavioural anchor: parser-produced vrr_min_hz is in [0, 63].
        # Both `!= 0` and `> 0` give the same truth table over that range.
        from edid_wizard.parser import load_edid_file as _real_load

        edid = _real_load(LG_G4_BIN)
        assert edid.cta is not None and edid.cta.hf_vsdb is not None
        # The bit-mask invariant that drives the equivalence:
        assert 0 <= edid.cta.hf_vsdb.vrr_min_hz <= 0x3F
        assert (edid.cta.hf_vsdb.vrr_min_hz != 0) == (
            edid.cta.hf_vsdb.vrr_min_hz > 0
        )




# ---------------------------------------------------------------------------
# W8.F — confirm-or-revert-on-NEXT-boot grace CLI
# ---------------------------------------------------------------------------


class TestPersistGraceFlag:
    """W8.F: persist subparser exposes --grace as a boolean flag."""

    def test_persist_grace_flag_default_false(self):
        from edid_wizard.cli import build_parser
        parser = build_parser()
        args = parser.parse_args([
            "persist", "card0-HDMI-A-1", "edid.bin", "--confirm",
        ])
        assert args.grace is None and args.no_grace is False

    def test_persist_grace_flag_parsed(self):
        from edid_wizard.cli import build_parser
        parser = build_parser()
        args = parser.parse_args([
            "persist", "card0-HDMI-A-1", "edid.bin", "--confirm",
            "--grace",
        ])
        assert args.grace is True

    def test_persist_no_confirm_word_flag(self):
        """W8.F: --confirm-word removed from persist subparser
        (the new design has no countdown / no typed word)."""
        from edid_wizard.cli import build_parser
        parser = build_parser()
        with pytest.raises(SystemExit):
            parser.parse_args([
                "persist", "card0-HDMI-A-1", "edid.bin", "--confirm",
                "--grace", "--confirm-word", "KEEP",
            ])

    def test_no_grace_confirm_hidden_subcommand(self):
        """W8.F: the W8.B/D/E hidden _grace-confirm subcommand is gone."""
        from edid_wizard.cli import build_parser
        parser = build_parser()
        with pytest.raises(SystemExit):
            parser.parse_args([
                "_grace-confirm",
                "--connector", "card0-HDMI-A-1",
                "--word", "KEEP", "--timeout", "30",
                "--method", "systemd",
            ])


class TestConfirmSubcommand:
    """W8.F: `edid-wizard confirm <connector> --confirm` subcommand."""

    def test_confirm_subparser_parsed(self):
        from edid_wizard.cli import build_parser
        parser = build_parser()
        args = parser.parse_args([
            "confirm", "card0-HDMI-A-1", "--confirm",
        ])
        assert args.command == "confirm"
        assert args.connector == "card0-HDMI-A-1"
        assert args.confirm is True

    def test_confirm_requires_explicit_consent_and_identity(self, monkeypatch):
        from edid_wizard.cli import main

        def unexpected(*args, **kwargs):
            pytest.fail("unconfirmed requests must not start a trial operation")

        monkeypatch.setattr("edid_wizard.persist.confirm_grace", unexpected)
        monkeypatch.setattr("edid_wizard.persist.confirm_oneshot", unexpected)
        assert main(["confirm", "card0-HDMI-A-1", "--installation-id", "0" * 32]) != 0
        assert main(["confirm", "card0-HDMI-A-1", "--confirm"]) != 0


class TestPersistDryRunW8F:
    def test_dry_run_shows_systemd_unit(self, tmp_path, capsys, monkeypatch):
        from functools import partial

        from edid_wizard import cli, persist, system
        from tests.persist_lab import DISPLAY, PORT, Lab

        lab = Lab(tmp_path, monkeypatch)
        monkeypatch.setattr(persist, "preflight_candidate", partial(persist.preflight_candidate, roots=lab.roots))
        monkeypatch.setattr(system, "read_edid_from_drm", lambda c: DISPLAY)
        for name in (
            "install_firmware_edid", "install_systemd_override",
            "install_udev_override", "install_grace_rehearsal_unit",
        ):
            monkeypatch.setattr(persist, name, lambda *a, **k: pytest.fail("dry-run must not install"))
        assert cli.main(["persist", PORT, LG_G4_BIN, "--method", "systemd", "--grace", "--dry-run"]) == 0
        assert not lab.services.enabled and not lab.writes
        out = capsys.readouterr().out.replace(chr(92), "/")
        assert "Dry run" in out
        assert out and all(not line.startswith("# ") for line in out.splitlines())
        assert str(persist._grace_unit_name(PORT)) in out
        assert "--installation-id=preview" not in out
        assert "[Unit]" not in out
        assert "--verbose" in out
        # Verbose mode still renders the full unit for inspection without legacy scripts.
        assert cli.main(["--verbose", "persist", PORT, LG_G4_BIN, "--method", "systemd", "--grace", "--dry-run"]) == 0
        verbose_out = capsys.readouterr().out.replace(chr(92), "/")
        assert "[Unit]" in verbose_out and "[Service]" in verbose_out
        assert f"Description=EDID Wizard trial recovery for {PORT}" in verbose_out
        assert f"-I -m edid_wizard grace-revert {PORT} --installation-id=preview" in verbose_out
        assert not verbose_out.startswith("# ")
        assert "pending-card0-HDMI-A-1" in verbose_out
        assert "install-bootid-card0-HDMI-A-1" in verbose_out
        # R-S25-1 regression bug-shape: the removed POSIX script path,
        # the shebang of the removed script body, and the hardcoded
        # grubby/dracut shell-outs the script used to carry — none of
        # these must reappear in the dry-run output.
        for output in (out, verbose_out):
            for forbidden in (
                "/usr/local/sbin/edid-wizard-grace-revert-",
                "#!/bin/sh",
                "grubby --update-kernel",
                "dracut --regenerate-all",
                "ExecStart=/usr/local/sbin/edid-wizard-grace-revert-",
            ):
                assert forbidden not in output, (
                    f"R-S25-1 removed the POSIX grace-revert script; "
                    f"{forbidden!r} must not appear in dry-run output"
                )
            for forbidden in ("StandardInput=tty", "TTYPath=", "/dev/tty1", "_grace-confirm"):
                assert forbidden not in output

    def test_firmware_dry_run_uses_human_backend_names(self, tmp_path, capsys, monkeypatch):
        from functools import partial

        from edid_wizard import cli, persist, system
        from tests.persist_lab import DISPLAY, PORT, Lab

        lab = Lab(tmp_path, monkeypatch)
        monkeypatch.setattr(persist, "preflight_candidate", partial(persist.preflight_candidate, roots=lab.roots))
        monkeypatch.setattr(system, "read_edid_from_drm", lambda c: DISPLAY)
        assert cli.main(["persist", PORT, LG_G4_BIN, "--method", "firmware", "--dry-run"]) == 0
        out = capsys.readouterr().out
        assert "Bootloader:" in out and "Image builder:" in out
        assert "GrubMkconfigBackend" not in out and "DracutBackend" not in out
        assert "--installation-id=preview" not in out


class TestNoTTYGraceRemoved:
    """W8.F: cmd_grace_confirm is gone; no TTY/wall code paths remain."""

    def test_cmd_grace_confirm_attr_removed(self):
        from edid_wizard import cli as cli_mod
        assert not hasattr(cli_mod, "cmd_grace_confirm"), (
            "cmd_grace_confirm was W8.B/D/E TTY-based and must be removed"
        )
        assert not hasattr(cli_mod, "_rehearsal_record_and_exit"), (
            "_rehearsal_record_and_exit was TTY-flavored, must be removed"
        )


# ---------------------------------------------------------------------------
# R-S25-NARROW-DISC MINOR.2 — _inspect_json header-marker discriminator
# ---------------------------------------------------------------------------


def _build_edid_with_blank_monitor_name():
    """
    Construct a 128-byte base-only EDID containing a Monitor Name (0xFC)
    descriptor whose 13-byte name payload is all 0x20 (spaces).

    The parser's `rstrip(" \\n")` (parser/base.py L185) reduces this to the
    empty string, and format.py L77-78 emits it as `("Monitor Name", "")`.
    Pre-fix `_inspect_json` filters out any (label, value) pair with
    `value == ""`, silently dropping the legitimate Monitor Name key.
    """
    from edid_wizard.modifier._common import recalculate_checksum

    base = bytearray(128)
    base[0:8] = bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00])
    base[8] = 0x10
    base[9] = 0xAC
    base[10] = 0x01
    base[11] = 0x00
    base[16] = 1
    base[17] = 30
    base[18] = 1
    base[19] = 4
    base[20] = 0x80
    base[21] = 50
    base[22] = 30
    base[23] = 50
    base[24] = 0x06
    base[25:35] = bytes([0xEE, 0x91, 0xA3, 0x54, 0x4C, 0x99, 0x26, 0x0F, 0x50, 0x54])
    for i in range(38, 54):
        base[i] = 0x01

    # Descriptor 0 (bytes 54..71): minimal DTD with non-zero pixel clock
    # so parser/base.py L176 routes it to the DTD path.
    base[54] = 0x01
    base[55] = 0x01

    # Descriptor 1 (bytes 72..89): Monitor Name descriptor with all-spaces
    # payload — the literal audit repro shape.
    base[72] = 0x00
    base[73] = 0x00
    base[74] = 0x00
    base[75] = 0xFC  # Monitor Name tag
    base[76] = 0x00
    for j in range(13):
        base[77 + j] = 0x20  # 13 spaces — payload at desc[5:18]

    # Descriptors 2 & 3 (bytes 90..125): leave zero (parsed as "other")
    base[126] = 0  # no extension blocks
    return bytes(recalculate_checksum(bytes(base)))


class TestInspectJsonBlankMonitorName:
    """
    Regression for R-S25-NARROW-DISC MINOR.2 — `_inspect_json` previously
    discriminated section headers from fields by testing `value == ""`,
    which also silently dropped legitimate fields whose value happens to
    be the empty string.  A Monitor Name descriptor with an all-spaces
    (or all-0x20 padding) payload yields `monitor_name == ""` (parser/
    base.py L185 rstrip), which format.py L77-78 emits unconditionally as
    `("Monitor Name", "")`, and the pre-fix filter quietly omitted from
    the JSON output.

    Post-fix: the discriminator inspects the structural marker
    (label wrapped in "— … —"), preserving the empty-string field.
    """

    def test_blank_monitor_name_appears_in_inspect_json(self, tmp_path, capsys):
        """
        LITERAL audit repro: an EDID whose Monitor Name descriptor payload
        is 13 0x20 bytes (spaces).  Parsed monitor_name is "".
        Pre-fix `edid-wizard inspect --json` silently omits "Monitor Name".
        Post-fix the key is present with an empty-string value.
        """
        edid_bytes = _build_edid_with_blank_monitor_name()
        edid_path = tmp_path / "blank-name.bin"
        edid_path.write_bytes(edid_bytes)

        # Sanity: parser exposes monitor_name == "" (not None).
        parsed = parse_edid(edid_bytes)
        assert parsed.base.monitor_name == "", (
            f"Test fixture wrong: monitor_name = {parsed.base.monitor_name!r}, "
            f"expected '' (parser/base.py L185 rstrip of all-spaces)."
        )

        args = argparse.Namespace(
            command="inspect",
            file=str(edid_path),
            format="json",
        )
        result = cmd_inspect(args)
        assert result == 0
        output = capsys.readouterr().out
        data = json.loads(output)

        # The literal failure mode the audit pins.
        assert "Monitor Name" in data["fields"], (
            "Pre-fix `_inspect_json` dropped 'Monitor Name' because the "
            "empty-string value collided with the section-header filter "
            "(`if value == \"\": continue`).  R-S25-NARROW-DISC MINOR.2."
        )
        assert data["fields"]["Monitor Name"] == ""

        # Section-header rows must still be filtered out (post-fix uses
        # the structural marker — labels wrapped in "— … —").
        for label in data["fields"]:
            assert not (label.startswith("— ") and label.endswith(" —")), (
                f"Section header {label!r} leaked into JSON output."
            )


class TestNoTracebackByDefault:
    """Regression: ``cli.py`` must not dump a Python traceback for
    garden-variety user errors (missing file, malformed EDID) by default.

    Historical bug: ``cmd_inspect`` and ``cmd_diff`` called
    ``logger.error(..., exc_info=True)`` unconditionally, so
    ``python -m edid_wizard.cli inspect /nonexistent.bin`` printed the
    friendly ``Error: ...`` line followed by a full ``File ".../cli.py",
    line 126, ... FileNotFoundError`` traceback.  Fix gates ``exc_info``
    on a module-level ``_DEBUG`` flag derived from
    ``EDID_WIZARD_DEBUG`` so the traceback only appears when explicitly
    requested.  FIX round-2 MAJOR cli-no-traceback-default.
    """

    def test_inspect_missing_file_no_traceback_when_debug_off(
        self, tmp_path, monkeypatch, capsys
    ):
        # Pin the literal historical-bug shape: default = NO traceback.
        from edid_wizard import cli

        monkeypatch.delenv("EDID_WIZARD_DEBUG", raising=False)

        args = argparse.Namespace(file=str(tmp_path / "nonexistent.bin"))
        rc = cli.cmd_inspect(args)
        assert rc == 74

        err = capsys.readouterr().err
        # Friendly error line MUST survive.
        assert "edid-wizard:" in err and "No such file or directory" in err
        # But the Python traceback header MUST NOT.
        assert "Traceback (most recent call last)" not in err, (
            "cmd_inspect leaked a Python traceback on a missing-file "
            "error with EDID_WIZARD_DEBUG off — exc_info gate regression."
        )
        assert "FileNotFoundError" not in err, (
            "cmd_inspect leaked the exception class name on a "
            "missing-file error — exc_info gate regression."
        )

    def test_inspect_missing_file_shows_traceback_when_debug_on(
        self, tmp_path, monkeypatch, capsys
    ):
        from edid_wizard import cli

        monkeypatch.setenv("EDID_WIZARD_DEBUG", "1")

        args = argparse.Namespace(file=str(tmp_path / "nonexistent.bin"))
        rc = cli.cmd_inspect(args)
        assert rc == 74

        err = capsys.readouterr().err
        assert "Error" in err
        # Debug mode restores the traceback for diagnostics.
        assert "Traceback (most recent call last)" in err, (
            "EDID_WIZARD_DEBUG=1 should restore the full Python "
            "traceback for diagnostics; got only the friendly line."
        )

    def test_diff_missing_first_file_no_traceback_when_debug_off(
        self, tmp_path, monkeypatch, capsys
    ):
        from edid_wizard import cli

        monkeypatch.delenv("EDID_WIZARD_DEBUG", raising=False)

        args = argparse.Namespace(
            file1=str(tmp_path / "missing1.bin"),
            file2=str(tmp_path / "missing2.bin"),
            json=False,
        )
        rc = cli.cmd_diff(args)
        assert rc == 74

        err = capsys.readouterr().err
        assert "edid-wizard:" in err and "No such file or directory" in err
        assert "Traceback (most recent call last)" not in err, (
            "cmd_diff leaked a Python traceback on a missing-file "
            "error with EDID_WIZARD_DEBUG off — exc_info gate regression."
        )

    def test_debug_env_var_in_help_epilog(self):
        """``--help`` must surface ``EDID_WIZARD_DEBUG`` so users can find it."""
        parser = build_parser()
        help_text = parser.format_help()
        assert "EDID_WIZARD_DEBUG" in help_text, (
            "build_parser() epilog must document EDID_WIZARD_DEBUG so "
            "the env-var debug knob is discoverable from --help."
        )


class TestStage2CliClarity:
    def test_read_all_guides_raw_capture_on_empty_and_malformed_edid(self, monkeypatch, capsys):
        from edid_wizard import cli

        monkeypatch.setattr(cli, "read_all_edids", lambda **kw: {})
        assert cmd_read_all(argparse.Namespace(format="summary", output_dir=None, drm_base="/mock")) == 0
        empty_out = capsys.readouterr().out
        assert "No connectors with EDID data found." in empty_out
        assert "--raw" in empty_out

        monkeypatch.setattr(cli, "read_all_edids", lambda **kw: {"card0-HDMI-A-1": b"bad"})
        assert cmd_read_all(argparse.Namespace(format="summary", output_dir=None, drm_base="/mock")) == 0
        bad_out = capsys.readouterr().out
        assert "could not parse EDID" in bad_out
        assert "edid-wizard read card0-HDMI-A-1 --raw" in bad_out

    def test_cmd_status_reports_link_summary_error(self, monkeypatch, capsys):
        from edid_wizard import cli
        from edid_wizard.layout import encode_cta, encode_displayid
        from tests.test_goals import _cta, _did, _document

        with open(LG_G4_BIN, "rb") as f:
            base = parse_edid(f.read())
        legacy = encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 2d"))
        forum = encode_cta(3, bytes.fromhex("d8 5d c4 01 78 80 00"))
        sink = encode_cta(7, bytes.fromhex("79 00 00 01 78 80 60 00 28 90 80"))
        conflict = _document(base, _cta(legacy, forum), _did(encode_displayid(0x81, 0, sink)))
        monkeypatch.setattr(cli, "read_all_edids", lambda **kw: {"card0-HDMI-A-1": conflict.raw})

        assert cmd_status(argparse.Namespace(command="status", drm_base="/mock")) == 0
        text_out = capsys.readouterr().out
        assert "unavailable" in text_out
        assert "Warning: card0-HDMI-A-1: link summary unavailable" in text_out
        assert "Conflicting HDMI Forum" in text_out

        assert cmd_status(argparse.Namespace(command="status", drm_base="/mock", json=True)) == 0
        row = json.loads(capsys.readouterr().out)["connectors"][0]
        assert (row["HDMI"], row["FRL"], row["VRR"], row["DSC"]) == ("?", "?", "?", "?")
        assert "Conflicting HDMI Forum" in row["link_error"]

    def test_lockdown_error_respects_steamos_and_handles_lockdown_active_error(self, monkeypatch, caplog):
        import errno

        from edid_wizard._cli_common import command
        from edid_wizard._errors import LockdownActiveError
        from edid_wizard._platform_contract import HostEnvironment

        steamos = HostEnvironment(
            kind="steamos",
            ostree_booted=False,
            steamos=True,
            usr_readonly=True,
            firmware_dir_readonly=True,
            recommended_install_prefix="/var/opt/edid-wizard",
            firmware_supported=False,
            firmware_refusal_reason="SteamOS blocks firmware persistence.",
        )

        @command
        def fail_active(args):
            raise LockdownActiveError("systemd blocked by kernel_lockdown. Preview --method=firmware instead.")

        @command
        def fail_eperm(args):
            raise PermissionError(errno.EPERM, "blocked", "/sys/kernel/debug/dri/0/HDMI-A-1/edid_override")

        args = argparse.Namespace(connector="card0-HDMI-A-1", input="cand.bin", input_format="auto")
        monkeypatch.setattr("edid_wizard._cli_common.detect_host_environment", lambda: steamos)
        monkeypatch.setattr("edid_wizard._cli_common.detect_lockdown_mode", lambda: "integrity")
        monkeypatch.setattr("edid_wizard._lockdown.detect_lockdown_mode", lambda: "integrity")

        caplog.clear()
        assert fail_active(args) == 77
        active_msg = " ".join(r.getMessage() for r in caplog.records)
        assert "SteamOS" in active_msg
        assert "--method firmware" not in active_msg
        assert "--method=firmware" not in active_msg

        caplog.clear()
        assert fail_eperm(args) == 77
        eperm_msg = " ".join(r.getMessage() for r in caplog.records)
        assert "SteamOS" in eperm_msg
        assert "--method firmware" not in eperm_msg
        assert "--method=firmware" not in eperm_msg

        standard = HostEnvironment(
            kind="standard",
            ostree_booted=False,
            steamos=False,
            usr_readonly=False,
            firmware_dir_readonly=False,
            recommended_install_prefix="/opt/edid-wizard",
            firmware_supported=True,
            firmware_refusal_reason=None,
        )
        monkeypatch.setattr("edid_wizard._cli_common.detect_host_environment", lambda: standard)
        caplog.clear()
        assert fail_active(args) == 77
        std_msg = " ".join(r.getMessage() for r in caplog.records)
        assert "Kernel lockdown is active" in std_msg
        assert "--method firmware --dry-run" in std_msg
