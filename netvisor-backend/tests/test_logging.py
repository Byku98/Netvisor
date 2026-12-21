"""Tests for the logging setup (issue #12: stdout logging in containers).

setup_logging() must attach a console handler to stdout regardless of
whether stdout is a tty — containers (k8s/Docker) have no tty and
`kubectl logs` shows only stdout. NETVISOR_LOG_STDOUT=false is the only
off switch (escape hatch for hosts where stdout is not a real log sink,
e.g. shared hosting under Passenger).
"""

import logging
import sys
from logging.handlers import RotatingFileHandler

import pytest
from pydantic import ValidationError

from src import logging as logging_module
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


# ── Size-based rotation (issue #31) ─────────────────────────────────────


def _file_handlers(root: logging.Logger) -> list[logging.FileHandler]:
    return [h for h in root.handlers if isinstance(h, logging.FileHandler)]


def _close_file_handlers(root: logging.Logger) -> None:
    for handler in _file_handlers(root):
        handler.close()


def test_file_handler_is_rotating_with_configured_limits(clean_root_logger, monkeypatch, tmp_path):
    """The file handler is a RotatingFileHandler wired to
    NETVISOR_LOG_MAX_BYTES / NETVISOR_LOG_BACKUP_COUNT."""
    monkeypatch.setattr(settings, "log_stdout", False)
    monkeypatch.setattr(settings, "log_max_bytes", 4096)
    monkeypatch.setattr(settings, "log_backup_count", 3)
    monkeypatch.setattr(logging_module, "LOG_DIR", tmp_path)
    setup_logging()
    handlers = _file_handlers(clean_root_logger)
    assert len(handlers) == 1
    handler = handlers[0]
    assert isinstance(handler, RotatingFileHandler)
    assert handler.maxBytes == 4096
    assert handler.backupCount == 3
    assert handler.baseFilename == str(tmp_path / "netvisor.log")
    assert handler.level == logging.DEBUG


def test_log_file_rolls_over_at_max_bytes(clean_root_logger, monkeypatch, tmp_path):
    """Real rollover in a temp dir: writing past max_bytes produces .1/.2
    backups and never more than backup_count of them."""
    monkeypatch.setattr(settings, "log_stdout", False)
    monkeypatch.setattr(settings, "log_max_bytes", 500)
    monkeypatch.setattr(settings, "log_backup_count", 2)
    monkeypatch.setattr(logging_module, "LOG_DIR", tmp_path)
    setup_logging(level=logging.INFO)
    try:
        logger = logging.getLogger("netvisor.rotation-test")
        for i in range(60):
            logger.info("rotation line %03d %s", i, "x" * 40)
    finally:
        _close_file_handlers(clean_root_logger)
    log_file = tmp_path / "netvisor.log"
    assert log_file.exists()
    assert (tmp_path / "netvisor.log.1").exists()
    assert (tmp_path / "netvisor.log.2").exists()
    assert not (tmp_path / "netvisor.log.3").exists()
    assert log_file.stat().st_size <= 500
    assert (tmp_path / "netvisor.log.1").stat().st_size <= 500


def test_zero_max_bytes_disables_rollover(clean_root_logger, monkeypatch, tmp_path):
    """max_bytes = 0 keeps the pre-#31 unbounded single-file behavior —
    RotatingFileHandler with maxBytes 0 never rolls over."""
    monkeypatch.setattr(settings, "log_stdout", False)
    monkeypatch.setattr(settings, "log_max_bytes", 0)
    monkeypatch.setattr(settings, "log_backup_count", 2)
    monkeypatch.setattr(logging_module, "LOG_DIR", tmp_path)
    setup_logging(level=logging.INFO)
    try:
        logger = logging.getLogger("netvisor.rotation-off-test")
        for i in range(60):
            logger.info("no-rotation line %03d %s", i, "y" * 40)
    finally:
        _close_file_handlers(clean_root_logger)
    log_file = tmp_path / "netvisor.log"
    assert log_file.stat().st_size > 1000
    assert not (tmp_path / "netvisor.log.1").exists()


# ── Log level knob (issue #31) ──────────────────────────────────────────


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("DEBUG", "DEBUG"),
        ("info", "INFO"),
        ("Warning", "WARNING"),
        ("error", "ERROR"),
        ("critical", "CRITICAL"),
    ],
)
def test_log_level_env_parsed_case_insensitively(monkeypatch, raw, expected):
    monkeypatch.setenv("NETVISOR_LOG_LEVEL", raw)
    assert Settings(_env_file=None).log_level == expected


def test_log_level_invalid_value_fails_loudly(monkeypatch):
    """A typo'd level fails the settings load instead of silently falling
    back to DEBUG."""
    monkeypatch.setenv("NETVISOR_LOG_LEVEL", "verbose")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_setup_logging_honors_log_level_setting(clean_root_logger, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "log_stdout", False)
    monkeypatch.setattr(settings, "log_level", "warning")
    monkeypatch.setattr(logging_module, "LOG_DIR", tmp_path)
    setup_logging()
    assert clean_root_logger.level == logging.WARNING
    for handler in _file_handlers(clean_root_logger):
        assert handler.level == logging.WARNING


def test_setup_logging_explicit_level_overrides_setting(clean_root_logger, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "log_stdout", False)
    monkeypatch.setattr(settings, "log_level", "ERROR")
    monkeypatch.setattr(logging_module, "LOG_DIR", tmp_path)
    setup_logging(level=logging.INFO)
    assert clean_root_logger.level == logging.INFO
    for handler in _file_handlers(clean_root_logger):
        assert handler.level == logging.INFO


# ── Rotation knob validation (issue #31) ────────────────────────────────


def test_log_rotation_env_overrides(monkeypatch):
    monkeypatch.setenv("NETVISOR_LOG_MAX_BYTES", "1048576")
    monkeypatch.setenv("NETVISOR_LOG_BACKUP_COUNT", "2")
    s = Settings(_env_file=None)
    assert s.log_max_bytes == 1048576
    assert s.log_backup_count == 2


def test_log_max_bytes_zero_is_allowed(monkeypatch):
    monkeypatch.setenv("NETVISOR_LOG_MAX_BYTES", "0")
    assert Settings(_env_file=None).log_max_bytes == 0


@pytest.mark.parametrize("raw", ["-1", "not-a-number"])
def test_log_max_bytes_invalid_fails_loudly(monkeypatch, raw):
    monkeypatch.setenv("NETVISOR_LOG_MAX_BYTES", raw)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize("raw", ["0", "-1", "not-a-number"])
def test_log_backup_count_invalid_fails_loudly(monkeypatch, raw):
    monkeypatch.setenv("NETVISOR_LOG_BACKUP_COUNT", raw)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
