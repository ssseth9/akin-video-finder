"""Reduce motion stops the progress bar's eased creep."""

import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

import akin_video_finder.gui.app as gui_app  # noqa: E402
from akin_video_finder.configuration.models import (  # noqa: E402
    AppearanceConfig,
    Config,
    RootConfig,
)
from akin_video_finder.persistence.repository import DatabaseRepository  # noqa: E402


@pytest.fixture()
def qapp():
    return QApplication.instance() or QApplication([])


def _window(tmp_path, *, reduce_motion: bool):
    cfg = Config(
        roots=[RootConfig(path=str(tmp_path))],
        appearance=AppearanceConfig(theme="light", reduce_motion=reduce_motion),
    )
    cfg = replace(
        cfg,
        reporting=replace(
            cfg.reporting, output_directory=str(tmp_path / "reports")
        ),
    )
    repo = DatabaseRepository(tmp_path / "v.db")
    win = gui_app.MainWindow(cfg, repo, tmp_path / "config.toml", defer_review=True)
    win._progress_peak = 50.0
    win._progress_shown = 10.0
    win.progress_bar.setMaximum(1000)
    return win, repo


def test_reduce_motion_snaps_to_the_last_reported_value(tmp_path, qapp):
    win, repo = _window(tmp_path, reduce_motion=True)
    win._tick_progress()

    assert win._progress_shown == 50.0
    assert win.progress_bar.value() == 500

    win._sheet_sweep.stop()
    win._sheet_sweep_idle.stop()
    win.sheet_loader.watchdog.stop()
    win.close()
    win.deleteLater()
    repo.close()


def test_without_reduce_motion_the_bar_still_eases(tmp_path, qapp):
    win, repo = _window(tmp_path, reduce_motion=False)
    win._tick_progress()

    assert 10.0 < win._progress_shown < 50.0
    assert 100 < win.progress_bar.value() < 500

    win._sheet_sweep.stop()
    win._sheet_sweep_idle.stop()
    win.sheet_loader.watchdog.stop()
    win.close()
    win.deleteLater()
    repo.close()
