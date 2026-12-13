"""Tests for the logging setup (issue #12: stdout logging in containers).

setup_logging() must attach a console handler to stdout regardless of
whether stdout is a tty — containers (k8s/Docker) have no tty and
`kubectl logs` shows only stdout. NETVISOR_LOG_STDOUT=false is the only
off switch (escape hatch for hosts where stdout is not a real log sink,
e.g. shared hosting under Passenger).
"""

import logging
import sys

import pytest

from src.config import Settings, settings
from src.logging import setup_logging


@pytest.fixture()
def clean_root_logger():
    """Isolate the process-wide root logger for one test.

    setup_logging() mutates the root logger (and the app import already
    ran it once), so snapshot the handlers/level, run the test against an
    empty root, then restore exactly.
    """
    root = logging.getLogger()
    saved_handlers = root.handlers[:]
    saved_level = root.level
    root.handlers[:] = []
    yield root
    # Detach the UTF-8 wrappers setup_logging() created around
    # sys.stdout.buffer BEFORE dropping the last reference: a garbage
    # collected TextIOWrapper close()s its underlying buffer, which would
    # break every later write to stdout in the test process.
    for handler in root.handlers:
        stream = getattr(handler, "stream", None)
        if (
            stream is not None
            and stream is not sys.stdout
            and getattr(stream, "buffer", None) is sys.stdout.buffer
        ):
            stream.detach()
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)


def _stdout_handlers(root: logging.Logger) -> list[logging.Handler]:
    """Handlers writing to stdout (directly or via the UTF-8 wrapper).

    Stream-identity based because pytest attaches its own LogCaptureHandler
    (a StringIO StreamHandler) to the root logger around every test — it is
    NOT a console handler and must not count.
    """
    return [
        h
        for h in root.handlers
        if isinstance(h, logging.StreamHandler)
        and not isinstance(h, logging.FileHandler)
        and (
            h.stream is sys.stdout
            or getattr(h.stream, "buffer", None) is getattr(sys.stdout, "buffer", None)
        )
    ]


def test_console_handler_attached_without_tty(clean_root_logger, monkeypatch):
    """Regression (issue #12): a non-tty stdout (k8s/Docker container) must
    still get a console handler — the old sys.stdout.isatty() gate sent
    every app log line into the void under `kubectl logs`."""
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    setup_logging()
    consoles = _stdout_handlers(clean_root_logger)
    assert len(consoles) == 1, "expected exactly one stdout console handler on non-tty stdout"
    # The handler writes to stdout — either the stream itself or the UTF-8
    # wrapper setup_logging() places around its buffer.
    assert any(
        h.stream is sys.stdout or getattr(h.stream, "buffer", None) is sys.stdout.buffer
        for h in consoles
    )


def test_log_stdout_false_removes_console_handler(clean_root_logger, monkeypatch):
    """NETVISOR_LOG_STDOUT=false (the Passenger escape hatch) must suppress
    the console handler while the file handler keeps running."""
    monkeypatch.setattr(settings, "log_stdout", False)
    setup_logging()
    assert not _stdout_handlers(clean_root_logger)
    assert any(isinstance(h, logging.FileHandler) for h in clean_root_logger.handlers)


def test_log_stdout_env_var_parsing(monkeypatch):
    """NETVISOR_LOG_STDOUT parses as a bool; unset defaults to on."""
    monkeypatch.setenv("NETVISOR_LOG_STDOUT", "0")
    assert Settings(_env_file=None).log_stdout is False
    monkeypatch.setenv("NETVISOR_LOG_STDOUT", "1")
    assert Settings(_env_file=None).log_stdout is True
    monkeypatch.delenv("NETVISOR_LOG_STDOUT", raising=False)
    assert Settings(_env_file=None).log_stdout is True
