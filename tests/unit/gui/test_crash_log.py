"""The crash log keeps real Qt faults, drops the offscreen noise, and rotates."""

import faulthandler
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QtMsgType  # noqa: E402

from akin_video_finder.gui.startup import _CrashLog, _is_quiet_qt_message  # noqa: E402


@pytest.fixture()
def no_faulthandler(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the test's crash-log handles away from the process-wide fault hook."""
    monkeypatch.setattr(faulthandler, "enable", lambda *args, **kwargs: None)
    monkeypatch.setattr(faulthandler, "disable", lambda: None)


def test_an_offscreen_capability_warning_is_dropped():
    assert _is_quiet_qt_message(
        "offscreen",
        QtMsgType.QtWarningMsg,
        "This plugin does not support propagateSizeHints()",
    )


def test_a_minimal_font_warning_is_dropped():
    assert _is_quiet_qt_message(
        "minimal",
        QtMsgType.QtWarningMsg,
        "QFontDatabase: Cannot find font directory /tmp/fonts",
    )


def test_an_offscreen_critical_message_is_kept():
    assert not _is_quiet_qt_message(
        "offscreen",
        QtMsgType.QtCriticalMsg,
        "This plugin does not support propagateSizeHints()",
    )


def test_an_offscreen_fatal_message_is_kept():
    assert not _is_quiet_qt_message(
        "offscreen",
        QtMsgType.QtFatalMsg,
        "This plugin does not support propagateSizeHints()",
    )


def test_a_windows_capability_warning_is_kept():
    assert not _is_quiet_qt_message(
        "windows",
        QtMsgType.QtWarningMsg,
        "This plugin does not support propagateSizeHints()",
    )


def test_a_windows_font_warning_is_kept():
    assert not _is_quiet_qt_message(
        "windows",
        QtMsgType.QtWarningMsg,
        "QFontDatabase: Cannot find font directory C:/fonts",
    )


def test_an_unrelated_offscreen_warning_is_kept():
    assert not _is_quiet_qt_message(
        "offscreen",
        QtMsgType.QtWarningMsg,
        "QWidget::setLayout: Attempting to set QLayout on a widget that already has a layout",
    )


def test_a_platform_parameter_does_not_defeat_the_match():
    assert _is_quiet_qt_message(
        "offscreen:fontengine=freetype",
        QtMsgType.QtWarningMsg,
        "This plugin does not support raise()",
    )


def test_the_crash_log_stays_a_single_file_below_the_cap(
    tmp_path: Path, no_faulthandler: None
) -> None:
    path = tmp_path / "crash.log"
    log = _CrashLog(path, 1024, 1)
    log.open()
    try:
        log.write("first\n")
        log.write("second\n")
    finally:
        log.close()

    assert path.read_text(encoding="utf-8") == "first\nsecond\n"
    assert not path.with_name("crash.log.1").exists()


def test_the_crash_log_rotates_and_keeps_one_previous_file(
    tmp_path: Path, no_faulthandler: None
) -> None:
    path = tmp_path / "crash.log"
    log = _CrashLog(path, 20, 1)
    log.open()
    try:
        log.write("a" * 15 + "\n")
        log.write("b" * 15 + "\n")
        log.write("c" * 15 + "\n")
    finally:
        log.close()

    assert path.read_text(encoding="utf-8") == "c" * 15 + "\n"
    assert path.with_name("crash.log.1").read_text(encoding="utf-8") == "b" * 15 + "\n"
    assert not path.with_name("crash.log.2").exists()


def test_an_oversized_crash_log_from_an_earlier_run_rotates_on_the_next_write(
    tmp_path: Path, no_faulthandler: None
) -> None:
    path = tmp_path / "crash.log"
    path.write_text("old" * 10 + "\n", encoding="utf-8")
    log = _CrashLog(path, 20, 1)
    log.open()
    try:
        log.write("new\n")
    finally:
        log.close()

    assert path.read_text(encoding="utf-8") == "new\n"
    assert path.with_name("crash.log.1").read_text(encoding="utf-8") == "old" * 10 + "\n"


def test_a_write_after_close_is_ignored(tmp_path: Path, no_faulthandler: None) -> None:
    path = tmp_path / "crash.log"
    log = _CrashLog(path, 1024, 1)
    log.open()
    log.close()

    log.write("after close\n")

    assert path.read_text(encoding="utf-8") == ""
