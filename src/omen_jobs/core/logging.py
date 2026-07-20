"""Structured logging configuration.

Two sinks, one event stream:

* **Console** - human-readable, colourised, for the operator watching a run.
* **JSONL file** - one JSON object per line, for querying a run after the
  fact ("show me every browser action for application 41").

structlog gives us key/value context binding, which is what makes the log
useful during a browser run: ``log.bind(site="lever", job_id=12)`` means
every subsequent line carries that context without repeating it.
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path
from typing import Any

import structlog

_CONFIGURED = False

# Keep individual log files bounded; a long scraping run is chatty.
_MAX_LOG_BYTES = 10 * 1024 * 1024
_LOG_BACKUP_COUNT = 5


def configure_logging(
    *,
    level: str = "INFO",
    log_file: Path | None = None,
    console: bool = True,
    force: bool = False,
) -> None:
    """Configure structlog and the stdlib logging bridge.

    Safe to call more than once; subsequent calls are ignored unless
    ``force`` is set, which keeps library imports from clobbering an
    already-configured application.

    Args:
        level: Minimum level name, e.g. ``"INFO"`` or ``"DEBUG"``.
        log_file: Destination for JSONL output. Its parent is created if
            needed. Pass ``None`` to disable file logging.
        console: Whether to also emit human-readable output to stderr.
        force: Reconfigure even if configuration already happened.
    """
    global _CONFIGURED
    if _CONFIGURED and not force:
        return

    numeric_level = getattr(logging, level.upper(), logging.INFO)

    # Processors shared by both sinks. Order matters: context first,
    # then enrichment, then rendering handled per-sink by the formatter.
    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.UnicodeDecoder(),
    ]

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    root.setLevel(numeric_level)

    if console:
        console_handler = logging.StreamHandler(sys.stderr)
        console_handler.setFormatter(
            structlog.stdlib.ProcessorFormatter(
                foreign_pre_chain=shared_processors,
                processors=[
                    structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                    structlog.dev.ConsoleRenderer(colors=sys.stderr.isatty()),
                ],
            )
        )
        root.addHandler(console_handler)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            log_file,
            maxBytes=_MAX_LOG_BYTES,
            backupCount=_LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setFormatter(
            structlog.stdlib.ProcessorFormatter(
                foreign_pre_chain=shared_processors,
                processors=[
                    structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                    structlog.processors.format_exc_info,
                    structlog.processors.JSONRenderer(),
                ],
            )
        )
        root.addHandler(file_handler)

    # Third-party libraries are verbose at DEBUG; keep them at WARNING.
    for noisy in ("httpx", "httpcore", "asyncio", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _CONFIGURED = True


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a bound structlog logger.

    Args:
        name: Logger name, conventionally the calling module's ``__name__``.

    Returns:
        A logger supporting ``.bind()`` for structured context.
    """
    return structlog.stdlib.get_logger(name)


def reset_logging() -> None:
    """Tear down logging configuration. Intended for test isolation."""
    global _CONFIGURED
    structlog.reset_defaults()
    root = logging.getLogger()
    for handler in list(root.handlers):
        handler.close()
        root.removeHandler(handler)
    _CONFIGURED = False


__all__ = ["configure_logging", "get_logger", "reset_logging"]
