"""Tests for edid_wizard.cli — argument parsing."""

import argparse
import json
import os

import pytest

from edid_wizard.cli import (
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
        """restore subcommand without --confirm should return error code 1."""

        parser = build_parser()
        args = parser.parse_args(
            ["restore", "backup.bin", "-o", "out.bin"]
        )
        assert args.confirm is False

        from edid_wizard.cli import cmd_restore

        result = cmd_restore(args)
        assert result == 1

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


def _setup_connectors_with_edid(tmp_path, names):
    """Helper: create connector dirs with the LG G4 fixture EDID."""
    with open(LG_G4_BIN, "rb") as f:
        edid_data = f.read()
    for name in names:
        d = tmp_path / name
        d.mkdir(parents=True)
        (d / "edid").write_bytes(edid_data)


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
    """Test cmd_inspect displays detailed EDID information."""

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
        assert "VIC 97: 3840x2160@60 Hz" in output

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
        assert "HF-VSDB version:" in output
        assert "Max FRL Rate:" in output
        assert "VRR:" in output

    def test_displayid_section(self, capsys):
        output = self._run_inspect(capsys)
        assert "DisplayID v" in output
        assert "Timings:" in output
        # DisplayID timings from the LG G4 fixture
        assert "3840x2160" in output
        assert "1920x1080" in output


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
        colorimetry=None,
        speaker=None,
        # DTD
        add_resolution=None,
        method=None,
        remove_dtd=None,
        target=None,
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
        assert "VRR range:" in output
        assert "40-144 Hz" in output
        assert "48-120 Hz" in output

    def test_modify_vrr_confirm(self, tmp_path):
        out_path = str(tmp_path / "out.bin")
        args = _modify_args(tmp_path, vrr_min=48, vrr_max=120, confirm=True, output=out_path)
        result = cmd_modify(args)
        assert result == 0
        with open(out_path, "rb") as f:
            modified = parse_edid(f.read())
        assert modified.cta.hf_vsdb.vrr_min_hz == 48
        assert modified.cta.hf_vsdb.vrr_max_hz == 120

    def test_modify_vrr_min_only(self, tmp_path, capsys):
        args = _modify_args(tmp_path, vrr_min=48, dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        # vrr_max should stay at 144 (current value)
        assert "48-144 Hz" in output


class TestModifyDsc:
    def test_modify_dsc_off_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, dsc="off", dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "DSC 1.2:" in output
        assert "yes" in output
        assert "no" in output

    def test_modify_dsc_on_confirm(self, tmp_path):
        # First disable, then re-enable
        out1 = str(tmp_path / "step1.bin")
        args1 = _modify_args(tmp_path, dsc="off", confirm=True, output=out1)
        assert cmd_modify(args1) == 0

        out2 = str(tmp_path / "step2.bin")
        args2 = _modify_args(tmp_path, dsc="on", confirm=True, file=out1, output=out2)
        assert cmd_modify(args2) == 0

        with open(out2, "rb") as f:
            modified = parse_edid(f.read())
        assert modified.cta.hf_vsdb.dsc_1p2 is True


class TestModifyTmds:
    def test_modify_tmds_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, tmds_rate=300, dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "TMDS rate:" in output
        assert "600 MHz" in output
        assert "300 MHz" in output

    def test_modify_tmds_confirm(self, tmp_path):
        out_path = str(tmp_path / "out.bin")
        args = _modify_args(tmp_path, tmds_rate=300, confirm=True, output=out_path)
        result = cmd_modify(args)
        assert result == 0
        with open(out_path, "rb") as f:
            modified = parse_edid(f.read())
        assert modified.cta.hf_vsdb.max_tmds_character_rate_mhz == 300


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
        assert result == 1


class TestModifyModelCode:
    def test_model_code_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, model_code=1234, dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "Model code:" in output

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
        assert "Serial number:" in output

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
        assert "Monitor name:" in output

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
        assert result == 1


class TestModifyScreenSize:
    def test_screen_size_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, screen_width=120, screen_height=68, dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "Screen width:" in output or "Screen height:" in output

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
        assert result == 1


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
        args = _modify_args(tmp_path, dsc_max_slices=4, dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_dsc_max_slices_invalid(self, tmp_path, capsys):
        args = _modify_args(tmp_path, dsc_max_slices=99, dry_run=True)
        result = cmd_modify(args)
        assert result == 1


class TestModifyDscMaxChunk:
    def test_dsc_max_chunk_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, dsc_max_chunk=32, dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_dsc_max_chunk_invalid(self, tmp_path, capsys):
        args = _modify_args(tmp_path, dsc_max_chunk=100, dry_run=True)
        result = cmd_modify(args)
        assert result == 1


class TestModifyDscFrlRate:
    def test_dsc_frl_rate_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, dsc_frl_rate=3, dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_dsc_frl_rate_invalid(self, tmp_path, capsys):
        args = _modify_args(tmp_path, dsc_frl_rate=10, dry_run=True)
        result = cmd_modify(args)
        assert result == 1


class TestModifyHdmiAddress:
    def test_hdmi_address_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, hdmi_address="1.0.0.0", dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_hdmi_address_invalid(self, tmp_path, capsys):
        args = _modify_args(tmp_path, hdmi_address="1.2.3", dry_run=True)
        result = cmd_modify(args)
        assert result == 1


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
        assert result == 1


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
        assert result == 1
        err = capsys.readouterr().err
        assert "Error" in err

    def test_add_audio_invalid_format(self, tmp_path, capsys):
        args = _modify_args(tmp_path, add_audio=["99", "2", "48"], dry_run=True)
        result = cmd_modify(args)
        assert result == 1


class TestModifyRemoveAudio:
    def test_remove_audio_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, remove_audio=0, dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "Audio formats:" in output

    def test_remove_audio_invalid_index(self, tmp_path, capsys):
        args = _modify_args(tmp_path, remove_audio=99, dry_run=True)
        result = cmd_modify(args)
        assert result == 1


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


class TestModifyColorimetry:
    def test_colorimetry_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, colorimetry=["bt2020_rgb=on", "dci_p3=off"], dry_run=True)
        result = cmd_modify(args)
        assert result == 0


class TestModifySpeaker:
    def test_speaker_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, speaker=["fl_fr=on", "lfe=on", "fc=off"], dry_run=True)
        result = cmd_modify(args)
        assert result == 0


class TestModifyAddResolution:
    def test_add_resolution_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, add_resolution="1920x1080@60", dry_run=True)
        result = cmd_modify(args)
        assert result == 0
        output = capsys.readouterr().out
        assert "Base DTDs:" in output

    def test_add_resolution_with_method(self, tmp_path, capsys):
        args = _modify_args(tmp_path, add_resolution="2560x1440@144", method="cvt-rb2", dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_add_resolution_cta_no_room(self, tmp_path, capsys):
        """LG G4 CTA block is full; adding resolution to CTA should fail gracefully."""
        args = _modify_args(tmp_path, add_resolution="1920x1080@60", target="cta", dry_run=True)
        result = cmd_modify(args)
        assert result == 1
        err = capsys.readouterr().err
        assert "Error" in err

    def test_add_resolution_invalid_format(self, tmp_path, capsys):
        args = _modify_args(tmp_path, add_resolution="notvalid", dry_run=True)
        result = cmd_modify(args)
        assert result == 1

    def test_add_resolution_gtf_method(self, tmp_path, capsys):
        args = _modify_args(tmp_path, add_resolution="1024x768@60", method="gtf", dry_run=True)
        result = cmd_modify(args)
        assert result == 0


class TestModifyRemoveDtd:
    def test_remove_dtd_base_dry_run(self, tmp_path, capsys):
        args = _modify_args(tmp_path, remove_dtd=0, target="base", dry_run=True)
        result = cmd_modify(args)
        assert result == 0

    def test_remove_dtd_cta_no_dtds(self, tmp_path, capsys):
        """LG G4 has no CTA DTDs; removing should fail gracefully."""
        args = _modify_args(tmp_path, remove_dtd=0, target="cta", dry_run=True)
        result = cmd_modify(args)
        assert result == 1
        err = capsys.readouterr().err
        assert "Error" in err

    def test_remove_dtd_invalid_index(self, tmp_path, capsys):
        args = _modify_args(tmp_path, remove_dtd=99, target="base", dry_run=True)
        result = cmd_modify(args)
        assert result == 1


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
