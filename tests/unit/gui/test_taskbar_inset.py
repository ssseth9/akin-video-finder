"""The bottom strip must clear the taskbar in every window state.

Regression: the inset that cleared a maximized window was a fixed 48 px and
applied only while maximized. On a 250 % display the taskbar is 61 logical
px, so even the maximized row kept its lower edge behind the bar, and a
restored window whose bottom sat under an always-visible taskbar got no
inset at all. The inset is now the measured overlap, and the normal window
is capped to the work area so a restore cannot put the strip under the bar.
"""

import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from PySide6.QtCore import (
    QRect,  # noqa: E402
)
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,  # noqa: E402
)

import akin_video_finder.gui.app as gui_app  # noqa: E402
from akin_video_finder.configuration.models import Config, RootConfig  # noqa: E402
from akin_video_finder.gui import (
    main_window,  # noqa: E402
)
from akin_video_finder.persistence.repository import DatabaseRepository  # noqa: E402

FULL = QRect(0, 0, 1536, 864)
RESERVED = QRect(0, 0, 1536, 803)


@pytest.fixture()
def qapp():
    return QApplication.instance() or QApplication([])


def _inset(window, *, available, full, taskbar, dpr=2.5):
    return main_window._bottom_taskbar_inset(
        window,
        available=available,
        full=full,
        taskbar=taskbar,
        device_pixel_ratio=dpr,
    )


class TestBottomTaskbarInset:
    """The overlap between the client area and the taskbar's top edge."""

    def test_reserved_taskbar_already_bounds_a_maximized_window(self):
        # The work area ends at row 802, the taskbar starts at row 803
        assert (
            _inset(
                QRect(0, 0, 1536, 803),
                available=RESERVED,
                full=FULL,
                taskbar=(3, 153),
            )
            == 0
        )

    def test_restored_window_under_the_taskbar_gets_the_hidden_rows(self):
        # Client rows 803..820 are behind the taskbar: 18 rows
        assert (
            _inset(
                QRect(0, 0, 1536, 821),
                available=RESERVED,
                full=FULL,
                taskbar=(3, 153),
            )
            == 18
        )

    def test_auto_hidden_taskbar_uses_its_measured_thickness(self):
        # The work area is whole; 153 physical px at DPR 2.5 is 61.2
        # logical px, and a ceiling keeps the row safely clear
        assert (
            _inset(
                QRect(0, 0, 1536, 864),
                available=FULL,
                full=FULL,
                taskbar=(3, 153),
            )
            == 62
        )

    def test_taskbar_on_another_edge_does_not_shorten_the_bottom(self):
        assert (
            _inset(
                QRect(0, 0, 1536, 864),
                available=FULL,
                full=FULL,
                taskbar=(1, 153),
            )
            == 0
        )

    def test_missing_taskbar_probe_leaves_a_full_screen_window_alone(self):
        assert (
            _inset(
                QRect(0, 0, 1536, 864),
                available=FULL,
                full=FULL,
                taskbar=None,
            )
            == 0
        )


def _window(tmp_path):
    config = Config(roots=[RootConfig(path=str(tmp_path))])
    config = replace(
        config,
        reporting=replace(config.reporting, output_directory=str(tmp_path / "reports")),
    )
    repo = DatabaseRepository(tmp_path / "v.db")
    win = gui_app.MainWindow(config, repo, tmp_path / "config.toml")
    win.reload_data()
    return win, repo


def test_the_inset_moves_the_bottom_and_keeps_the_top_margin(qapp, tmp_path, monkeypatch):
    win, repo = _window(tmp_path)
    try:
        assert win.centralWidget().layout().contentsMargins().top() == 8
        monkeypatch.setattr(win, "_bottom_taskbar_overlap", lambda: 17)
        win._apply_bottom_taskbar_margin()
        margins = win.centralWidget().layout().contentsMargins()
        assert margins.bottom() == 17
        assert margins.top() == 8
    finally:
        win._sheet_sweep.stop()
        win._sheet_sweep_idle.stop()
        win.sheet_loader.watchdog.stop()
        win.close()
        win.deleteLater()
        repo.close()
