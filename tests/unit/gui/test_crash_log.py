"""The crash log keeps real Qt faults and drops the offscreen noise."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QtMsgType  # noqa: E402

from akin_video_finder.gui.startup import _is_quiet_qt_message  # noqa: E402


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
