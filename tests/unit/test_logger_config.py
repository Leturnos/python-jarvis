import logging
import os
from logging.handlers import RotatingFileHandler
from unittest.mock import patch

import pytest

from core.infra.logger_config import setup_logger


@pytest.fixture(autouse=True)
def restore_production_logger():
    """Teardown fixture that restores the 'Jarvis' logger state to production configurations

    to prevent other tests running in the same pytest process from facing closed/orphaned file handles.
    """
    yield
    setup_logger()  # restores setup targeting production paths


def test_setup_logger_uses_rotating_file_handler(tmp_path):
    # Act
    jarvis_logger = setup_logger(log_dir=str(tmp_path))

    # Find the RotatingFileHandler in the "Jarvis" logger handlers
    rotating_handlers = [
        h for h in jarvis_logger.handlers if isinstance(h, RotatingFileHandler)
    ]

    assert len(rotating_handlers) == 1, (
        "RotatingFileHandler not found in 'Jarvis' logger handlers"
    )

    handler = rotating_handlers[0]
    normalized_path = os.path.normpath(handler.baseFilename)

    # Assert configurations
    assert os.path.dirname(normalized_path) == str(tmp_path)
    assert os.path.basename(normalized_path) == "jarvis.log"
    assert handler.maxBytes == 5_000_000
    assert handler.backupCount == 3
    assert handler.encoding == "utf-8"


def test_setup_logger_default_level_is_info(tmp_path):
    # Remove env var if set
    original_env = os.environ.get("JARVIS_LOG_LEVEL")
    if "JARVIS_LOG_LEVEL" in os.environ:
        del os.environ["JARVIS_LOG_LEVEL"]

    try:
        jarvis_logger = setup_logger(log_dir=str(tmp_path))
        assert jarvis_logger.level == logging.INFO
    finally:
        if original_env is not None:
            os.environ["JARVIS_LOG_LEVEL"] = original_env


def test_setup_logger_honors_env_level_override(tmp_path):
    # Force override to DEBUG
    original_env = os.environ.get("JARVIS_LOG_LEVEL")
    os.environ["JARVIS_LOG_LEVEL"] = "DEBUG"

    try:
        jarvis_logger = setup_logger(log_dir=str(tmp_path))
        assert jarvis_logger.level == logging.DEBUG
    finally:
        if original_env is not None:
            os.environ["JARVIS_LOG_LEVEL"] = original_env
        else:
            del os.environ["JARVIS_LOG_LEVEL"]


def test_rotation_actually_occurs(tmp_path):
    # Setup custom small RotatingFileHandler on a separate test logger
    log_file = tmp_path / "rotation_test.log"
    handler = RotatingFileHandler(
        log_file, maxBytes=100, backupCount=2, encoding="utf-8"
    )

    logger = logging.getLogger("rotation_test_logger")
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)

    # Write enough lines to exceed 100 bytes
    for _ in range(10):
        logger.debug("x" * 20)

    # Clean up handlers to release file locks on Windows
    logger.removeHandler(handler)
    handler.close()

    # Assert that rotation occurred and backup file exists
    assert os.path.exists(str(log_file))
    assert os.path.exists(str(tmp_path / "rotation_test.log.1"))


def test_setup_logger_uses_get_app_root_for_default_dir(tmp_path):
    fake_root = tmp_path / "fake_app_root"
    fake_root.mkdir()
    expected_log_dir = fake_root / "logs"

    with patch(
        "core.infra.logger_config.get_app_root", return_value=fake_root
    ) as mock_get_root:
        jarvis_logger = setup_logger(log_dir=None)
        mock_get_root.assert_called()

        rotating_handlers = [
            h for h in jarvis_logger.handlers if isinstance(h, RotatingFileHandler)
        ]
        assert len(rotating_handlers) == 1
        handler = rotating_handlers[0]
        normalized_path = os.path.normpath(handler.baseFilename)
        assert os.path.dirname(normalized_path) == str(expected_log_dir)
        assert os.path.basename(normalized_path) == "jarvis.log"
        assert expected_log_dir.exists()


def test_setup_logger_skips_stream_handler_when_stderr_is_none(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.stderr", None)
    jarvis_logger = setup_logger(log_dir=str(tmp_path))

    stream_handlers = [
        h for h in jarvis_logger.handlers if type(h) is logging.StreamHandler
    ]
    assert stream_handlers == []
    jarvis_logger.info("log without stderr should not fail")


def test_setup_logger_handles_mkdir_oserror_gracefully(tmp_path, monkeypatch):
    from pathlib import Path

    def failing_mkdir(self, *args, **kwargs):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(Path, "mkdir", failing_mkdir)
    jarvis_logger = setup_logger(log_dir=str(tmp_path / "readonly_logs"))
    assert jarvis_logger.name == "Jarvis"
    jarvis_logger.info("still logs without crashing")


def test_setup_logger_unwritable_file_degrades_once_without_delay_spam(
    tmp_path, monkeypatch, capsys
):
    def failing_rfh(*args, **kwargs):
        # Verify delay=True is NOT used (either omitted or False)
        assert kwargs.get("delay", False) is False
        raise PermissionError("Access denied")

    monkeypatch.setattr("core.infra.logger_config.RotatingFileHandler", failing_rfh)
    jarvis_logger = setup_logger(log_dir=str(tmp_path))

    rotating_handlers = [
        h for h in jarvis_logger.handlers if isinstance(h, RotatingFileHandler)
    ]
    assert rotating_handlers == []

    # Warning should have been emitted to StreamHandler (attached before file setup)
    captured = capsys.readouterr()
    assert "Could not open log file handler" in captured.err

    # Subsequent emits must not raise or trigger handleError
    with patch("logging.Handler.handleError") as mock_handle_err:
        jarvis_logger.info("subsequent log line")
        mock_handle_err.assert_not_called()
