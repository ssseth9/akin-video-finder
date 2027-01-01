"""Application entry point for the Akin Video Finder GUI."""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from akin_video_finder.configuration.models import Config
from akin_video_finder.gui import main_window
from akin_video_finder.gui.main_window import MainWindow
from akin_video_finder.gui.resources import _app_icon
from akin_video_finder.gui.startup import _apply_appearance, _install_crash_logging
from akin_video_finder.infrastructure.console_signals import ignore_ctrl_c
from akin_video_finder.persistence.repository import DatabaseRepository

__all__ = ["MainWindow", "run_gui"]


def run_gui(config: Config, config_path: Path) -> int:
    """Launch the review GUI for the configured database."""
    if sys.platform == "win32":
        # python.exe has no app manifest, so Windows guesses DPI awareness.
        # Declare per-monitor V2 before QApplication exists — crisp text
        # when the window moves between displays at different scaling.
        import ctypes

        with contextlib.suppress(AttributeError, OSError):
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

    # Ctrl+C is a copy shortcut in a window, and this window's Stop button is
    # the only stop. Launched from a console, a stray press would raise
    # KeyboardInterrupt out of the Qt event loop and take the window — and the
    # scan inside it — down mid-write. Ignore it before the loop exists.
    ignore_ctrl_c()
    _install_crash_logging(config)
    if config.appearance.scale != 1.0:
        os.environ["QT_SCALE_FACTOR"] = f"{config.appearance.scale:g}"
    app = QApplication(sys.argv[:1])
    _apply_appearance(app, config)
    # Application-wide, so dialogs and the taskbar group carry it too
    app.setWindowIcon(_app_icon())
    repository = DatabaseRepository(Path(config.database.path))
    # Scans left at 'running' belong to a killed process — no worker can
    # still be alive in a fresh GUI, so mark them interrupted up front
    repository.mark_interrupted_scans()
    window = MainWindow(config, repository, config_path, defer_review=True)
    main_window._ACTIVE_WINDOW = window
    window.showMaximized()
    # A console launched as Administrator can keep the foreground while the
    # child GUI creates its window. Ask for it once now and once after the
    # first event-loop pass, so the review window is not invisible behind the
    # terminal that started it.
    with contextlib.suppress(AttributeError):
        window.raise_()
        window.activateWindow()
        QTimer.singleShot(0, window.activateWindow)
    code = app.exec()
    repository.close()
    return code
