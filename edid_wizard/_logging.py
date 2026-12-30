"""Logging factory for edid-wizard.

Use ``get_logger(__name__)`` at module top to obtain a configured logger
that writes to ``stderr`` with a consistent timestamped format.  The
factory is idempotent: repeated calls for the same name return the same
logger and never re-attach handlers.

Children inherit the package threshold. The CLI can change it with
``--debug``, ``--verbose`` or ``--quiet``. Library callers see ``WARNING``
and above by default.

The internal :class:`_DynamicStderrHandler` resolves ``sys.stderr`` at
*emit* time rather than handler-construction time, so the logger plays
nicely with test harnesses (such as pytest's ``capsys``) that replace
``sys.stderr`` after import.

Structured (JSON) output
------------------------

Setting the environment variable ``EDID_WIZARD_LOG_FORMAT`` to ``"json"``
switches the handler formatter to :class:`JSONFormatter`, which emits a
single compact JSON object per record with fields::

    timestamp, level, logger, message

plus any ``extra={...}`` fields the caller supplied (e.g. ``request_id``,
``operation``, ``connector``) and ``exc_type`` / ``exc_message`` /
``exc_traceback`` when ``exc_info`` is captured. The default value
(unset or anything other than ``"json"``) leaves the existing plaintext
format in place. The CLI exposes the same toggle via ``--log-format``.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import sys
from typing import Any

__all__ = ["get_logger", "JSONFormatter", "apply_log_format"]


_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"

_ENV_VAR = "EDID_WIZARD_LOG_FORMAT"
_JSON_VALUE = "json"
_PACKAGE = logging.getLogger("edid_wizard")
if _PACKAGE.level == logging.NOTSET:
    _PACKAGE.setLevel(logging.WARNING)

# LogRecord attributes that JSONFormatter must NOT echo as "extras".
# Anything outside this set on the record dict is treated as a caller-
# supplied extra field and copied into the JSON payload.
_STD_LOGRECORD_ATTRS: frozenset[str] = frozenset({
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "message", "asctime", "taskName",
})


class JSONFormatter(logging.Formatter):
    """Emit log records as one-line JSON objects.

    Each record yields a JSON object with at minimum ``timestamp``
    (ISO 8601, UTC), ``level``, ``logger``, and ``message``. Any keys on
    the record that are not standard ``LogRecord`` attributes are
    included as extras — this is the documented escape hatch for
    ``logger.info("msg", extra={"connector": "card1-HDMI-A-1"})``.

    When ``exc_info`` is captured (``logger.error(..., exc_info=True)``
    inside an ``except`` block), the formatter adds ``exc_type``,
    ``exc_message``, and ``exc_traceback`` so structured log
    pipelines (Loki, Datadog, etc.) can index/alert on the type
    cleanly.

    The output is compact (``separators=(",", ":")``) — log shippers
    parse it line-by-line and a stray space per field adds up at
    volume. ``default=str`` keeps the formatter from raising on
    unexpected value types (``Path``, ``Exception``, etc.).
    """

    def format(self, record: logging.LogRecord) -> str:  # noqa: D401
        ts = _dt.datetime.fromtimestamp(
            record.created, tz=_dt.timezone.utc
        ).isoformat()
        payload: dict[str, Any] = {
            "timestamp": ts,
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        # Extras: any LogRecord attribute that isn't part of the
        # built-in set above. This is how Python's stdlib surfaces
        # ``extra={...}`` to formatters.
        for key, value in record.__dict__.items():
            if key in _STD_LOGRECORD_ATTRS:
                continue
            if key.startswith("_"):
                continue
            payload[key] = value
        if record.exc_info:
            exc_type, exc_value, _tb = record.exc_info
            if exc_type is not None:
                payload["exc_type"] = exc_type.__name__
            if exc_value is not None:
                payload["exc_message"] = str(exc_value)
            # Render the formatted traceback via the stdlib helper so
            # callers get the same text they'd see in plaintext mode.
            payload["exc_traceback"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, separators=(",", ":"))


class _DynamicStderrHandler(logging.StreamHandler):  # type: ignore[type-arg]
    """A :class:`StreamHandler` that always writes to the current ``sys.stderr``.

    The standard :class:`StreamHandler` captures a reference to the
    stream at construction time; that breaks test harnesses that swap
    ``sys.stderr`` (e.g. ``capsys``).  This subclass resolves the stream
    on every call so log output follows whatever ``sys.stderr`` is in
    effect right now.
    """

    def __init__(self) -> None:
        super().__init__()

    @property
    def stream(self):  # type: ignore[no-untyped-def]
        return sys.stderr

    @stream.setter
    def stream(self, value):  # type: ignore[no-untyped-def]
        # Accept assignments from the parent ``StreamHandler.__init__``
        # but always defer to ``sys.stderr`` at emit time.
        return

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "_suppress_stderr", False):
            return
        super().emit(record)


def _select_formatter() -> logging.Formatter:
    """Return the formatter dictated by ``EDID_WIZARD_LOG_FORMAT``.

    ``"json"`` (case-insensitive) selects :class:`JSONFormatter`; any
    other value (including unset) falls back to the legacy plaintext
    format. Centralised here so both ``get_logger`` and the test suite
    can share the env-var contract.
    """
    raw = os.environ.get(_ENV_VAR, "")
    if raw.strip().lower() == _JSON_VALUE:
        return JSONFormatter()
    return logging.Formatter(_FORMAT)


def apply_log_format(fmt: str | None) -> None:
    """Reformat existing handlers. Only an explicit choice overrides the environment."""
    if fmt is not None:
        os.environ[_ENV_VAR] = _JSON_VALUE if fmt == "json" else ""
    new_formatter = _select_formatter()
    for name, candidate in list(logging.Logger.manager.loggerDict.items()):
        if name != _PACKAGE.name and not name.startswith(_PACKAGE.name + "."):
            continue
        if not isinstance(candidate, logging.Logger):
            continue
        for handler in candidate.handlers:
            if isinstance(handler, _DynamicStderrHandler):
                handler.setFormatter(new_formatter)


def get_logger(name: str) -> logging.Logger:
    """Return a stderr logger configured with the project format.

    Calling this multiple times for the same name is safe and returns
    the same ``logging.Logger`` instance without attaching duplicate
    handlers.  The default level is :data:`logging.WARNING`; callers may
    raise or lower this on the returned logger.
    """
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = _DynamicStderrHandler()
        handler.setFormatter(_select_formatter())
        logger.addHandler(handler)
    return logger
