"""The scan log rotates at a size cap so repeated runs cannot fill the disk."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

import akin_video_finder.cli.main as cli_main


@contextmanager
def _isolated_root_logging() -> Iterator[logging.Logger]:
    """Run setup_logging against a root logger with no other handlers."""
    root = logging.getLogger()
    original_handlers = list(root.handlers)
    original_level = root.level
    for handler in original_handlers:
        root.removeHandler(handler)
    try:
        yield root
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
            handler.close()
        for handler in original_handlers:
            root.addHandler(handler)
        root.setLevel(original_level)


def test_setup_logging_installs_a_rotating_file_handler(tmp_path: Path) -> None:
    with _isolated_root_logging() as root:
        cli_main.setup_logging("INFO", str(tmp_path / "scan.log"))

        handlers = [h for h in root.handlers if isinstance(h, RotatingFileHandler)]
    assert len(handlers) == 1
    assert handlers[0].maxBytes == cli_main._LOG_MAX_BYTES
    assert handlers[0].backupCount == cli_main._LOG_BACKUP_COUNT


def test_the_scan_log_rotates_and_keeps_only_the_configured_backups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_main, "_LOG_MAX_BYTES", 256)
    monkeypatch.setattr(cli_main, "_LOG_BACKUP_COUNT", 2)
    log_path = tmp_path / "scan.log"
    with _isolated_root_logging():
        cli_main.setup_logging("INFO", str(log_path))
        logger = logging.getLogger("akin_video_finder.test_log_rotation")
        for index in range(100):
            logger.info("entry %03d %s", index, "x" * 40)

    backup_one = log_path.with_name("scan.log.1")
    backup_two = log_path.with_name("scan.log.2")
    assert backup_one.exists()
    assert backup_two.exists()
    assert not log_path.with_name("scan.log.3").exists()
    for path in (log_path, backup_one, backup_two):
        assert path.stat().st_size <= 256
    assert "entry 099" in log_path.read_text(encoding="utf-8")
