"""The sheet link opens the real frame, and the overlay loads both sides."""

import os
import threading
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

import akin_video_finder.gui.app as gui_app  # noqa: E402


@pytest.fixture()
def qapp():
    return QApplication.instance() or QApplication([])


def _png(tmp_path: Path) -> bytes:
    image = QImage(4, 4, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    path = tmp_path / "frame.png"
    assert image.save(str(path))
    return path.read_bytes()


def test_a_tile_click_maps_to_its_grid_cell(qapp):
    view = gui_app.SheetView()
    view.resize(400, 300)
    seen: list[int] = []
    view.tile_clicked.connect(seen.append)

    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(250, 80))

    # 4 columns by 3 rows: x=250 is column 2, y=80 is row 0.
    assert seen == [2]


def test_the_overlay_loads_both_frames(qapp, tmp_path, monkeypatch):
    png = _png(tmp_path)
    monkeypatch.setattr(gui_app, "extract_frame_png", lambda *args, **kwargs: png)
    parent = QWidget()
    parent.resize(800, 600)
    parent.show()
    overlay = gui_app.FrameOverlay(
        parent,
        Path("C:/videos/a.mp4"),
        Path("C:/videos/b.mp4"),
        12.5,
        "ffmpeg",
    )
    overlay._loader.wait(2000)
    qapp.processEvents()

    assert not overlay._left_image.isNull()
    assert not overlay._right_image.isNull()
    assert overlay._error == ""

    overlay.close()
    parent.close()


def test_the_wheel_zooms_both_frames_together(qapp, tmp_path, monkeypatch):
    png = _png(tmp_path)
    monkeypatch.setattr(gui_app, "extract_frame_png", lambda *args, **kwargs: png)
    parent = QWidget()
    overlay = gui_app.FrameOverlay(
        parent, Path("a.mp4"), Path("b.mp4"), 1.0, "ffmpeg"
    )
    overlay._loader.wait(2000)
    qapp.processEvents()

    class Wheel:
        def angleDelta(self):  # noqa: N802 - mirrors QWheelEvent
            return QPoint(0, 120)

        def accept(self):
            return None

    before = overlay._zoom
    overlay.wheelEvent(Wheel())
    assert overlay._zoom > before
    overlay.close()
    parent.close()


def test_a_left_click_outside_the_frames_closes_the_overlay(qapp, tmp_path, monkeypatch):
    png = _png(tmp_path)
    monkeypatch.setattr(gui_app, "extract_frame_png", lambda *args, **kwargs: png)
    parent = QWidget()
    overlay = gui_app.FrameOverlay(
        parent, Path("a.mp4"), Path("b.mp4"), 1.0, "ffmpeg"
    )
    overlay._loader.wait(2000)
    qapp.processEvents()
    overlay.resize(800, 600)
    closed: list[bool] = []
    overlay.close = lambda: closed.append(True)

    # 800x600: each 4:4 picture is 388 px square, centred in its half and
    # starting at y=106; (400, 20) is the gap above both.
    QTest.mouseClick(overlay, Qt.MouseButton.LeftButton, pos=QPoint(400, 20))

    assert closed == [True]
    parent.close()


def test_a_left_press_on_a_frame_starts_dragging_not_closing(qapp, tmp_path, monkeypatch):
    png = _png(tmp_path)
    monkeypatch.setattr(gui_app, "extract_frame_png", lambda *args, **kwargs: png)
    parent = QWidget()
    overlay = gui_app.FrameOverlay(
        parent, Path("a.mp4"), Path("b.mp4"), 1.0, "ffmpeg"
    )
    overlay._loader.wait(2000)
    qapp.processEvents()
    overlay.resize(800, 600)
    closed: list[bool] = []
    overlay.close = lambda: closed.append(True)

    # The centre of the left picture, which spans x 8..396 and y 106..494.
    QTest.mousePress(overlay, Qt.MouseButton.LeftButton, pos=QPoint(202, 300))

    assert not closed
    assert overlay._dragging

    QTest.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=QPoint(202, 300))

    assert not overlay._dragging
    assert not closed
    parent.close()


def test_closing_while_frames_load_keeps_the_loader_alive(qapp, tmp_path, monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def slow(*args, **kwargs):
        started.set()
        release.wait(2)
        return None

    monkeypatch.setattr(gui_app, "extract_frame_png", slow)
    parent = QWidget()
    overlay = gui_app.FrameOverlay(
        parent, Path("a.mp4"), Path("b.mp4"), 1.0, "ffmpeg"
    )
    loader = overlay._loader
    assert started.wait(1)
    overlay.close()
    qapp.processEvents()

    # The overlay is delete-on-close, but the running QThread must outlive it.
    assert loader in gui_app._FRAME_LOADERS

    release.set()
    assert loader.wait(2000)
    qapp.processEvents()
    assert loader not in gui_app._FRAME_LOADERS
    parent.close()

