"""Tests for the ``edid_wizard._logging`` factory and the T4.E error
discipline conversions in :mod:`edid_wizard.cli`.

S19 audit — error-logging-discipline sub-lane (T4.E).
"""

from __future__ import annotations

import json
import logging
import sys

import pytest

from edid_wizard._logging import (
    JSONFormatter,
    _DynamicStderrHandler,
    apply_log_format,
    get_logger,
)

# ---------------------------------------------------------------------------
# get_logger factory contract
# ---------------------------------------------------------------------------


class TestGetLoggerFactory:
    def test_returns_logging_logger(self) -> None:
        logger = get_logger("edid_wizard._logging_test.basic")
        assert isinstance(logger, logging.Logger)

    def test_is_idempotent_returns_same_instance(self) -> None:
        a = get_logger("edid_wizard._logging_test.idempotent")
        b = get_logger("edid_wizard._logging_test.idempotent")
        assert a is b

    def test_idempotent_does_not_duplicate_handlers(self) -> None:
        name = "edid_wizard._logging_test.no_dup_handlers"
        first = get_logger(name)
        n0 = len(first.handlers)
        for _ in range(5):
            get_logger(name)
        assert len(first.handlers) == n0
        assert n0 == 1

    def test_default_level_is_warning(self) -> None:
        # All thresholds come from the package, including for newly imported modules.
        logger = get_logger("edid_wizard._logging_test.default_level")
        assert logger.level == logging.NOTSET
        assert logger.getEffectiveLevel() == logging.WARNING

    def test_formatter_is_set_with_project_format(self) -> None:
        logger = get_logger("edid_wizard._logging_test.format")
        handler = logger.handlers[0]
        fmt = handler.formatter
        assert fmt is not None
        # The project format includes asctime, levelname, name, message.
        # We assert on the format string rather than a synthesised record
        # to keep the test independent of time/process state.
        fmt_str = fmt._fmt or ""
        assert "%(asctime)s" in fmt_str
        assert "%(levelname)s" in fmt_str
        assert "%(name)s" in fmt_str
        assert "%(message)s" in fmt_str

    def test_handler_writes_to_current_stderr(self) -> None:
        logger = get_logger("edid_wizard._logging_test.dynamic_stream")
        handler = logger.handlers[0]
        assert isinstance(handler, _DynamicStderrHandler)
        # The dynamic handler exposes the current sys.stderr at attribute
        # access time, not the value captured at construction.
        assert handler.stream is sys.stderr


# ---------------------------------------------------------------------------
# Regression: converted error path emits a captured stderr message
# ---------------------------------------------------------------------------


class TestCliErrorLoggingRegression:
    """T4.E migrated ``print(..., file=sys.stderr)`` to ``logger.error``.

    These tests pin two contracts:

    1. The error message reaches ``sys.stderr`` so existing ``capsys``
       assertions continue to fire.
    2. The logging hierarchy actually records the event (so callers that
       attach their own handlers — e.g. ``caplog`` — see it too).
    """

    def test_apply_or_die_logs_error_via_logger(self, caplog: pytest.LogCaptureFixture) -> None:
        from edid_wizard.cli import _apply_or_die, _ModifyAbort

        def boom(edid, **kw):  # type: ignore[no-untyped-def]
            raise ValueError("bad input")

        caplog.set_level(logging.ERROR, logger="edid_wizard.cli")
        with pytest.raises(_ModifyAbort):
            _apply_or_die(None, boom, "doing the thing")

        # Recorded via the logging hierarchy.
        assert any(
            "doing the thing" in rec.message and rec.levelno == logging.ERROR
            for rec in caplog.records
        )

    def test_apply_or_die_error_reaches_stderr(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from edid_wizard.cli import _apply_or_die, _ModifyAbort

        def boom(edid, **kw):  # type: ignore[no-untyped-def]
            raise ValueError("bad input")

        with pytest.raises(_ModifyAbort):
            _apply_or_die(None, boom, "doing the thing")

        err = capsys.readouterr().err
        # The substring must survive whatever decoration the formatter
        # adds (timestamp, level, logger name).
        assert "Error doing the thing: bad input" in err

    def test_cmd_inspect_missing_file_logs_to_stderr(
        self,
        tmp_path,
        capsys: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import argparse

        from edid_wizard._cli_common import EX_IOERR
        from edid_wizard.cli import cmd_inspect

        monkeypatch.delenv("EDID_WIZARD_LOG_FORMAT", raising=False)
        args = argparse.Namespace(file=str(tmp_path / "nonexistent.bin"))
        with caplog.at_level(logging.ERROR, logger="edid_wizard.cli"):
            rc = cmd_inspect(args)
        assert rc == EX_IOERR
        err = capsys.readouterr().err
        assert "edid-wizard:" in err
        assert any(
            rec.levelno == logging.ERROR and "nonexistent.bin" in rec.message
            for rec in caplog.records
        )


# ---------------------------------------------------------------------------
# JSON formatter contract
# ---------------------------------------------------------------------------


def _make_record(
    *,
    name: str = "edid_wizard.test",
    level: int = logging.INFO,
    msg: str = "hello",
    args: tuple = (),
    extra: dict | None = None,
    exc_info=None,
) -> logging.LogRecord:
    """Build a LogRecord with optional ``extra`` mirroring stdlib behaviour."""
    record = logging.LogRecord(
        name=name,
        level=level,
        pathname=__file__,
        lineno=10,
        msg=msg,
        args=args,
        exc_info=exc_info,
    )
    if extra:
        for k, v in extra.items():
            setattr(record, k, v)
    return record


class TestJSONFormatter:
    def test_json_formatter_emits_required_fields(self) -> None:
        fmt = JSONFormatter()
        record = _make_record(msg="hello world")
        line = fmt.format(record)
        payload = json.loads(line)
        # Required keys per spec.
        for key in ("timestamp", "level", "logger", "message"):
            assert key in payload, f"missing required key: {key}"
        assert payload["level"] == "INFO"
        assert payload["logger"] == "edid_wizard.test"
        assert payload["message"] == "hello world"
        # ISO 8601 timestamp with timezone.
        assert "T" in payload["timestamp"]

    def test_json_formatter_includes_extra_fields(self) -> None:
        fmt = JSONFormatter()
        record = _make_record(
            msg="hello",
            extra={"connector": "card1-HDMI-A-1", "request_id": "abcd1234"},
        )
        payload = json.loads(fmt.format(record))
        assert payload["connector"] == "card1-HDMI-A-1"
        assert payload["request_id"] == "abcd1234"

    def test_json_formatter_compact_output(self) -> None:
        """No whitespace after colons/commas keeps log-line bytes minimal."""
        fmt = JSONFormatter()
        line = fmt.format(_make_record(msg="hi"))
        assert ", " not in line  # compact separators
        assert ": " not in line
        # And it's a single line.
        assert "\n" not in line

    def test_json_formatter_includes_exc_info(self) -> None:
        fmt = JSONFormatter()
        try:
            raise ValueError("boom")
        except ValueError:
            exc = sys.exc_info()
        record = _make_record(
            level=logging.ERROR, msg="failed", exc_info=exc,
        )
        payload = json.loads(fmt.format(record))
        assert payload["exc_type"] == "ValueError"
        assert payload["exc_message"] == "boom"
        assert "Traceback" in payload["exc_traceback"]

    def test_json_formatter_format_args_interpolated(self) -> None:
        """``logger.info("x=%s", 1)`` style formatting still works."""
        fmt = JSONFormatter()
        record = _make_record(msg="value=%s", args=(42,))
        payload = json.loads(fmt.format(record))
        assert payload["message"] == "value=42"


# ---------------------------------------------------------------------------
# EDID_WIZARD_LOG_FORMAT env var switch
# ---------------------------------------------------------------------------


class TestEnvVarFormatSwitch:
    def test_env_var_switches_to_json(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EDID_WIZARD_LOG_FORMAT", "json")
        logger = get_logger(
            "edid_wizard._logging_test.env_json"
        )
        handler = logger.handlers[0]
        assert isinstance(handler.formatter, JSONFormatter)

    def test_default_format_is_text(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("EDID_WIZARD_LOG_FORMAT", raising=False)
        logger = get_logger(
            "edid_wizard._logging_test.env_text_default"
        )
        handler = logger.handlers[0]
        # Plaintext mode uses logging.Formatter (NOT JSONFormatter)
        # with the project pattern.
        assert isinstance(handler.formatter, logging.Formatter)
        assert not isinstance(handler.formatter, JSONFormatter)
        fmt_str = (handler.formatter._fmt or "")
        assert "%(asctime)s" in fmt_str
        assert "%(levelname)s" in fmt_str

    def test_env_var_unknown_value_falls_back_to_text(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EDID_WIZARD_LOG_FORMAT", "yaml")
        logger = get_logger(
            "edid_wizard._logging_test.env_unknown_value"
        )
        handler = logger.handlers[0]
        assert not isinstance(handler.formatter, JSONFormatter)

    def test_apply_log_format_reformats_existing_handler(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``apply_log_format`` swaps formatters on already-attached handlers."""
        monkeypatch.delenv("EDID_WIZARD_LOG_FORMAT", raising=False)
        logger = get_logger(
            "edid_wizard._logging_test.apply_format_swap"
        )
        # Starts in text mode.
        assert not isinstance(logger.handlers[0].formatter, JSONFormatter)
        # Flip to JSON via the CLI wiring helper.
        apply_log_format("json")
        assert isinstance(logger.handlers[0].formatter, JSONFormatter)
        # Flip back.
        apply_log_format("text")
        assert not isinstance(logger.handlers[0].formatter, JSONFormatter)


# ---------------------------------------------------------------------------
# Backend-module loggers come from the factory
# ---------------------------------------------------------------------------


class TestBackendModuleLoggers:
    def test_bootloader_backends_use_factory_logger(self) -> None:
        """``_bootloader_backends.logger`` is the factory's instance.

        Pins migration off the bare ``logging.getLogger(__name__)`` to
        the project's ``get_logger`` factory so the module respects
        CLI-wide verbosity (--debug / --verbose / --quiet).
        """
        from edid_wizard import _bootloader_backends
        from edid_wizard._logging import get_logger as factory

        assert _bootloader_backends.logger is factory(
            "edid_wizard._bootloader_backends"
        )

    def test_initramfs_backends_use_factory_logger(self) -> None:
        from edid_wizard import _initramfs_backends
        from edid_wizard._logging import get_logger as factory

        assert _initramfs_backends.logger is factory(
            "edid_wizard._initramfs_backends"
        )

    def test_bootloader_backends_logger_handler_is_dynamic_stderr(self) -> None:
        """Factory hook-up means the dynamic stderr handler is attached."""
        from edid_wizard import _bootloader_backends

        # The module-level logger may have inherited handlers from a
        # parent through propagation, so we walk to find the dynamic
        # handler attached via the factory.
        own_handlers = _bootloader_backends.logger.handlers
        assert any(
            isinstance(h, _DynamicStderrHandler) for h in own_handlers
        )
