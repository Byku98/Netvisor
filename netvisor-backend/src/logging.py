"""Logging configuration for NetVisor backend."""

import io
import logging
import sys
from pathlib import Path

from src.config import settings

# Server-side log dir — NETVISOR_LOG_DIR overrides (see Settings.log_dir);
# default stays the historical <backend>/logs next to the app root. The
# Docker image creates and mounts /app/logs (its own volume, issue #12).
LOG_DIR = Path(settings.log_dir)
LOG_DIR.mkdir(parents=True, exist_ok=True)


def setup_logging(level: int = logging.DEBUG) -> None:
    """Configure root logger with console + file handlers."""

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)-24s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger()
    root.setLevel(level)

    # Console handler — ON by default (issue #12): containers (k8s/Docker)
    # have no tty and `kubectl logs` shows only stdout, so the old
    # sys.stdout.isatty() gate made every app log line vanish there
    # (kubectl logs showed just uvicorn's own lines). The only escape hatch
    # is NETVISOR_LOG_STDOUT=false for hosts where stdout is not a real log
    # sink (shared hosting: Passenger pipes stdout into the web server's
    # error log and closes it -> BrokenPipe spam).
    if settings.log_stdout and sys.stdout is not None:
        # Wrap the raw buffer in UTF-8 so non-ASCII log lines survive on any
        # console codepage (Windows cp1252 dev boxes included). Fall back to
        # the raw stream when stdout exposes no buffer (WSGI/test capture
        # objects). StreamHandler flushes after every record, so the lines
        # reach `kubectl logs -f` immediately.
        try:
            utf8_stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            utf8_stdout = sys.stdout
        console = logging.StreamHandler(utf8_stdout)
        console.setLevel(level)
        console.setFormatter(fmt)
        root.addHandler(console)

    # File handler — persistent log
    file_handler = logging.FileHandler(LOG_DIR / "netvisor.log", encoding="utf-8")
    file_handler.setLevel(level)
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    # Quiet down noisy libraries
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("watchfiles").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    """Get a named logger."""
    return logging.getLogger(f"netvisor.{name}")
