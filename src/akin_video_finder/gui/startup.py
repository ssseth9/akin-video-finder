"""Startup crash logging and application-wide theme setup for the GUI."""

import atexit
import contextlib
import ctypes
import faulthandler
import os
import sys
import threading
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from PySide6.QtCore import QEvent, QObject, Qt, QtMsgType, qInstallMessageHandler
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from akin_video_finder import __version__
from akin_video_finder.configuration.models import Config
from akin_video_finder.gui import theme as ui_theme
from akin_video_finder.gui.theme import set_high_contrast

_TITLE_BAR_DARK: bool | None = None
_TITLE_BAR_FILTER: Any = None
_TITLE_BAR_FILTER_APP: Any = None

# The palette the platform handed us before an explicit theme replaced it.
# "Follow system" restores this rather than the style's standard palette: the
# Windows 11 style's standard palette is light even on a dark desktop, while
# the application's startup palette already carries the OS choice.
_SYSTEM_PALETTE: QPalette | None = None


# The crash log holds startup, exit, and fault entries only, so 1 MB with one
# previous file is enough to keep the latest history.
_CRASH_LOG_MAX_BYTES = 1024 * 1024
_CRASH_LOG_BACKUP_COUNT = 1


class _CrashLog:
    """Append crash entries to one file and rotate it at a size cap.

    faulthandler writes native faults through the same file descriptor, so a
    rotation disables it, closes and renames the old file, opens a fresh one,
    and enables faulthandler again on the new descriptor.
    """

    def __init__(self, path: Path, max_bytes: int, backup_count: int) -> None:
        self._path = path
        self._max_bytes = max_bytes
        self._backup_count = backup_count
        self._handle: TextIO | None = None
        self._size = 0
        self._native_enabled = False

    def open(self) -> None:
        self._handle = open(  # noqa: SIM115 - kept open for faulthandler
            self._path, "a", encoding="utf-8", buffering=1
        )
        self._size = self._path.stat().st_size
        faulthandler.enable(self._handle, all_threads=True)
        self._native_enabled = True

    def close(self) -> None:
        if self._native_enabled:
            faulthandler.disable()
            self._native_enabled = False
        if self._handle is not None:
            self._handle.close()
            self._handle = None

    def write(self, text: str) -> None:
        if self._handle is None:
            return
        encoded_size = len(text.encode("utf-8"))
        if self._size and self._size + encoded_size > self._max_bytes:
            self._rotate()
            if self._handle is None:
                return
        self._handle.write(text)
        self._handle.flush()
        self._size += encoded_size

    def _rotate(self) -> None:
        if self._native_enabled:
            faulthandler.disable()
            self._native_enabled = False
        if self._handle is not None:
            self._handle.close()
            self._handle = None
        self._rotate_files()
        self.open()

    def _rotate_files(self) -> None:
        try:
            for index in range(self._backup_count, 1, -1):
                source = self._backup_path(index - 1)
                if source.exists():
                    source.replace(self._backup_path(index))
            self._path.replace(self._backup_path(1))
        except OSError:
            # Another process may hold the file open, or the directory may
            # have turned read-only. Keep appending instead of losing entries.
            pass

    def _backup_path(self, index: int) -> Path:
        return self._path.with_name(f"{self._path.name}.{index}")


_crash_log: _CrashLog | None = None

# The offscreen and minimal QPA plugins report every capability they do not
# implement, and a PySide6 wheel without bundled fonts reports the missing
# directory on first font access. Neither is a fault, but left in the crash
# log they bury the real entries.
_QUIET_QT_PREFIXES = (
    "This plugin does not support ",
    "QFontDatabase: Cannot find font directory",
)


def _is_quiet_qt_message(platform: str, mode: QtMsgType, message: str) -> bool:
    """True for the offscreen/minimal plugin notices that are not faults.

    The filter is limited to those platforms and to warnings. A real Windows
    warning, a critical message, or a fatal message must still reach the log.
    The platform may carry a parameter after a colon, so only the name before
    the colon is compared.
    """
    name = platform.split(":", 1)[0].strip().lower()
    return (
        name in {"offscreen", "minimal"}
        and mode == QtMsgType.QtWarningMsg
        and message.startswith(_QUIET_QT_PREFIXES)
    )


def _crash_log_path(config: Config) -> Path:
    configured = getattr(config.logging, "file_path", None)
    if configured:
        return Path(configured).with_name("video-dupes-crash.log")
    app_data = os.environ.get("APPDATA")
    if app_data:
        return Path(app_data) / "akin-video-finder" / "akin-video-finder-crash.log"
    return Path.home() / "akin-video-finder-crash.log"


def _install_crash_logging(config: Config) -> Path:
    """Record Python, Qt, and native-fault crashes to a file.

    A window can disappear without a Python traceback when Qt or a native
    library faults. faulthandler covers the native fault; the hooks cover an
    exception raised from a Qt slot or a worker thread. The log is separate
    from the normal scan log so a crash is not buried in sheet requests.
    """
    global _crash_log
    path = _crash_log_path(config)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        path = Path.home() / "akin-video-finder-crash.log"
    log = _CrashLog(path, _CRASH_LOG_MAX_BYTES, _CRASH_LOG_BACKUP_COUNT)
    log.open()
    _crash_log = log

    def write(text: str) -> None:
        log.write(text)

    def exception_hook(exc_type: type[BaseException], exc: BaseException, tb: Any) -> None:
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        write(f"\n[{datetime.now(UTC).isoformat()}] UNHANDLED PYTHON EXCEPTION\n{text}\n")
        if sys.stderr is not None:
            sys.stderr.write(text)

    def thread_hook(args: Any) -> None:
        text = "".join(
            traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
        )
        write(
            f"\n[{datetime.now(UTC).isoformat()}] UNHANDLED THREAD EXCEPTION "
            f"({args.thread.name})\n{text}\n"
        )

    sys.excepthook = exception_hook
    threading.excepthook = thread_hook

    # The offscreen/minimal QPA plugins the GUI tests run on report every
    # capability they do not implement, and a PySide6 wheel without bundled
    # fonts reports the missing directory on first font access. Neither is a
    # fault; left in, they bury the real entries in the log. Only those
    # platforms and only warnings are dropped.
    quiet_platform = os.environ.get("QT_QPA_PLATFORM", "")

    def qt_handler(mode: Any, _context: Any, message: str) -> None:
        if mode in (
            QtMsgType.QtWarningMsg,
            QtMsgType.QtCriticalMsg,
            QtMsgType.QtFatalMsg,
        ):
            if _is_quiet_qt_message(quiet_platform, mode, message):
                return
            write(f"[{datetime.now(UTC).isoformat()}] Qt {mode}: {message}\n")

    qInstallMessageHandler(qt_handler)
    write(
        f"\n[{datetime.now(UTC).isoformat()}] GUI START "
        f"version={__version__} cwd={Path.cwd()} argv={sys.argv}\n"
    )

    def clean_exit() -> None:
        write(f"[{datetime.now(UTC).isoformat()}] GUI CLEAN EXIT\n")
        log.close()

    atexit.register(clean_exit)
    return path


def _set_native_color_scheme(theme: str | None) -> None:
    """Make the platform style draw its own controls in the chosen theme.

    The Windows 11 style picks combo boxes, checkboxes, spin boxes, sliders
    and plain push buttons from the *OS* color scheme, not from the palette.
    A light palette over a dark desktop therefore kept dark-mode glyphs and
    white combo text on light surfaces — the light theme looked painted in
    two different schemes. Asking Qt for the matching scheme first makes
    those widgets follow the palette. ``None`` clears the request so the OS
    choice applies again, and a Qt build without ``setColorScheme`` keeps its
    old behaviour. Without a ``QGuiApplication`` there are no platform hints
    to read, so the request is dropped instead of warning.
    """
    if QGuiApplication.instance() is None:
        return
    hints = QGuiApplication.styleHints()
    setter = getattr(hints, "setColorScheme", None)
    if setter is None:
        return
    if theme is None:
        scheme = Qt.ColorScheme.Unknown
    else:
        scheme = Qt.ColorScheme.Dark if theme == "dark" else Qt.ColorScheme.Light
    with contextlib.suppress(Exception):
        setter(scheme)


def _apply_native_title_bar(window: QWidget, dark: bool | None) -> None:
    """Match the Windows native caption bar to the app theme."""
    if dark is None or sys.platform != "win32":
        return
    app = QApplication.instance()
    if (
        app is not None
        and isinstance(app, QGuiApplication)
        and app.platformName() in {"offscreen", "minimal"}
    ):
        return
    if not isinstance(window, QWidget) or not window.isWindow():
        return
    try:
        hwnd = ctypes.c_void_p(int(window.winId()))
    except (RuntimeError, ValueError):
        return
    value = ctypes.c_int(1 if dark else 0)
    with contextlib.suppress(AttributeError, OSError):
        dwmapi = ctypes.windll.dwmapi
        for attribute in (20, 19):
            result = dwmapi.DwmSetWindowAttribute(
                hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)
            )
            if result == 0:
                break


class _TitleBarThemeFilter(QObject):
    """Apply the current title-bar theme to every new top-level window."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Show and isinstance(watched, QWidget):
            _apply_native_title_bar(watched, _TITLE_BAR_DARK)
        return False


def _install_title_bar_filter(app: QApplication) -> None:
    global _TITLE_BAR_FILTER, _TITLE_BAR_FILTER_APP
    if _TITLE_BAR_FILTER is not None and _TITLE_BAR_FILTER_APP is app:
        return
    _TITLE_BAR_FILTER = _TitleBarThemeFilter()
    _TITLE_BAR_FILTER_APP = app
    app.installEventFilter(_TITLE_BAR_FILTER)


def _apply_title_bar_theme(app: QApplication) -> None:
    global _TITLE_BAR_DARK
    if not isinstance(app, QGuiApplication):
        return
    window_color = app.palette().color(QPalette.ColorRole.Window)
    _TITLE_BAR_DARK = window_color.lightness() < 128
    _install_title_bar_filter(app)
    for window in app.topLevelWidgets():
        _apply_native_title_bar(window, _TITLE_BAR_DARK)


def _apply_appearance(app: QApplication, config: Config) -> None:
    """Apply the configured theme, contrast, and motion preference.

    Scale is applied earlier through ``QT_SCALE_FACTOR`` because Qt only reads
    it when the application starts. Theme and contrast can be applied to a
    running window by rebuilding it; scale becomes visible on the next start.
    """
    global _SYSTEM_PALETTE
    if _SYSTEM_PALETTE is None and isinstance(app, QGuiApplication):
        _SYSTEM_PALETTE = QPalette(app.palette())
    appearance = config.appearance
    set_high_contrast(appearance.high_contrast)
    if appearance.theme == "system":
        # A live switch back to Follow system must undo an earlier explicit
        # palette and native scheme; a fresh process would have neither.
        _set_native_color_scheme(None)
        if _SYSTEM_PALETTE is not None:
            app.setPalette(QPalette(_SYSTEM_PALETTE))
    if appearance.theme in {"light", "dark"}:
        _set_native_color_scheme(appearance.theme)
        palette = QPalette()
        if appearance.theme == "dark":
            window, text, base, raised = (
                QColor("#2d2d2d"),
                QColor("#e6e8ea"),
                QColor("#26272a"),
                QColor("#333333"),
            )
        else:
            # The palette follows the active light tokens so high contrast
            # reaches native controls and every dialog surface too, not only
            # the widgets that paint their own QSS.
            window = QColor(ui_theme.TOKENS["page"][0])
            text = QColor(ui_theme.TOKENS["text"][0])
            base = QColor(ui_theme.TOKENS["surface"][0])
            raised = QColor(ui_theme.TOKENS["surface_raised"][0])
        palette.setColor(QPalette.ColorRole.Window, window)
        palette.setColor(QPalette.ColorRole.WindowText, text)
        palette.setColor(QPalette.ColorRole.Base, base)
        palette.setColor(QPalette.ColorRole.AlternateBase, raised)
        palette.setColor(QPalette.ColorRole.Text, text)
        palette.setColor(QPalette.ColorRole.Button, raised)
        palette.setColor(QPalette.ColorRole.ButtonText, text)
        palette.setColor(QPalette.ColorRole.ToolTipBase, base)
        palette.setColor(QPalette.ColorRole.ToolTipText, text)
        palette.setColor(QPalette.ColorRole.PlaceholderText, text)
        if appearance.theme == "light":
            # The OS accent is teal on this desktop; leaving it in the light
            # palette made sliders and radio buttons a different accent from
            # every blue button on the page. Dark keeps the OS roles exactly
            # as it had them.
            accent = QColor(ui_theme.TOKENS["accent"][0])
            accent_fg = QColor(ui_theme.TOKENS["accent_fg"][0])
            accent_text = QColor(ui_theme.TOKENS["accent_text"][0])
            palette.setColor(QPalette.ColorRole.Highlight, accent)
            palette.setColor(QPalette.ColorRole.HighlightedText, accent_fg)
            palette.setColor(QPalette.ColorRole.Accent, accent)
            palette.setColor(QPalette.ColorRole.Link, accent_text)
            palette.setColor(QPalette.ColorRole.LinkVisited, accent_text)
        app.setPalette(palette)
    effects_enabled = not appearance.reduce_motion
    for effect_name in (
        "UI_AnimateMenu",
        "UI_AnimateCombo",
        "UI_AnimateTooltip",
        "UI_FadeMenu",
        "UI_FadeTooltip",
    ):
        effect = getattr(Qt.UIEffect, effect_name, None)
        if effect is not None:
            with contextlib.suppress(Exception):
                app.setEffectEnabled(effect, effects_enabled)
    _apply_title_bar_theme(app)
