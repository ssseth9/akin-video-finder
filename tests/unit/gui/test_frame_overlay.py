"""The sheet link opens the real frame, and the overlay loads both sides."""

import gc
import os
import threading
import weakref
from pathlib import Path
from typing import override

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt  # noqa: E402
from PySide6.QtGui import (  # noqa: E402
    QColor,
    QImage,  # noqa: E402
)
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from akin_video_finder.gui import (
    cards,  # noqa: E402
    frame_overlay,  # noqa: E402
)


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
    view = cards.SheetView()
    view.resize(400, 300)
    seen: list[int] = []
    view.tile_clicked.connect(seen.append)

    QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(250, 80))

    # 4 columns by 3 rows: x=250 is column 2, y=80 is row 0.
    assert seen == [2]


def test_the_overlay_loads_both_frames(qapp, tmp_path, monkeypatch):
    png = _png(tmp_path)
    monkeypatch.setattr(frame_overlay, "extract_frame_png", lambda *args, **kwargs: png)
    parent = QWidget()
    parent.resize(800, 600)
    parent.show()
    overlay = frame_overlay.FrameOverlay(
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
    monkeypatch.setattr(frame_overlay, "extract_frame_png", lambda *args, **kwargs: png)
    parent = QWidget()
    overlay = frame_overlay.FrameOverlay(parent, Path("a.mp4"), Path("b.mp4"), 1.0, "ffmpeg")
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
    monkeypatch.setattr(frame_overlay, "extract_frame_png", lambda *args, **kwargs: png)
    parent = QWidget()
    overlay = frame_overlay.FrameOverlay(parent, Path("a.mp4"), Path("b.mp4"), 1.0, "ffmpeg")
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
    monkeypatch.setattr(frame_overlay, "extract_frame_png", lambda *args, **kwargs: png)
    parent = QWidget()
    overlay = frame_overlay.FrameOverlay(parent, Path("a.mp4"), Path("b.mp4"), 1.0, "ffmpeg")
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

    monkeypatch.setattr(frame_overlay, "extract_frame_png", slow)
    parent = QWidget()
    overlay = frame_overlay.FrameOverlay(parent, Path("a.mp4"), Path("b.mp4"), 1.0, "ffmpeg")
    loader = overlay._loader
    assert started.wait(1)
    overlay.close()
    qapp.processEvents()

    # The overlay is delete-on-close, but the running QThread must outlive it.
    assert loader in frame_overlay._FRAME_LOADERS

    release.set()
    assert loader.wait(2000)
    qapp.processEvents()
    assert loader not in frame_overlay._FRAME_LOADERS
    parent.close()


def test_the_overlay_is_an_opaque_top_level_window_above_its_host(qapp, tmp_path, monkeypatch):
    png = _png(tmp_path)
    monkeypatch.setattr(frame_overlay, "extract_frame_png", lambda *args, **kwargs: png)
    host = QWidget()
    host.resize(400, 300)
    host.setStyleSheet("background: #ffffff;")
    host.show()
    overlay = frame_overlay.FrameOverlay(host, Path("a.mp4"), Path("b.mp4"), 1.0, "ffmpeg")
    overlay.show()
    qapp.processEvents()
    try:
        assert overlay.isWindow()
        assert overlay.parentWidget() is None
        assert overlay.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
        assert not overlay.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        screen = host.screen() or QApplication.primaryScreen()
        assert overlay.geometry() == screen.geometry()
        assert overlay._backdrop is not None
        assert not overlay._backdrop.isNull()
        shot = overlay.grab().toImage()
        pixel = shot.pixelColor(shot.width() // 2, 4)
        assert pixel.alpha() == 255
    finally:
        overlay.close()
        host.close()


def test_the_overlay_stays_alive_when_its_caller_drops_the_reference(qapp, tmp_path, monkeypatch):
    png = _png(tmp_path)
    monkeypatch.setattr(frame_overlay, "extract_frame_png", lambda *args, **kwargs: png)
    host = QWidget()
    host.resize(400, 300)
    host.show()
    overlay = frame_overlay.FrameOverlay(host, Path("a.mp4"), Path("b.mp4"), 1.0, "ffmpeg")
    overlay.show()
    qapp.processEvents()
    reference = weakref.ref(overlay)
    assert overlay in frame_overlay._FRAME_OVERLAYS
    del overlay
    gc.collect()
    qapp.processEvents()
    live = reference()
    assert live is not None
    assert live.isVisible()
    live.close()
    qapp.processEvents()
    assert live not in frame_overlay._FRAME_OVERLAYS
    host.close()


def test_the_overlay_covers_the_host_and_the_extra_window(qapp, tmp_path, monkeypatch):
    png = _png(tmp_path)
    monkeypatch.setattr(frame_overlay, "extract_frame_png", lambda *args, **kwargs: png)
    host = QWidget()
    host.resize(400, 300)
    host.move(10, 10)
    host.show()
    cover = QWidget()
    cover.setWindowFlags(Qt.WindowType.Window)
    cover.resize(300, 220)
    cover.move(80, 90)
    cover.show()
    overlay = frame_overlay.FrameOverlay(
        host, Path("a.mp4"), Path("b.mp4"), 1.0, "ffmpeg", cover=cover
    )
    overlay.show()
    qapp.processEvents()
    try:
        screen = host.screen() or QApplication.primaryScreen()
        area = overlay.geometry()
        assert area == screen.geometry()
        assert area.contains(QRect(host.mapToGlobal(QPoint(0, 0)), host.size()))
        assert area.contains(cover.frameGeometry())
    finally:
        overlay.close()
        cover.close()
        host.close()


def test_the_overlay_stays_full_screen_when_its_host_moves_or_resizes(qapp, tmp_path, monkeypatch):
    png = _png(tmp_path)
    monkeypatch.setattr(frame_overlay, "extract_frame_png", lambda *args, **kwargs: png)
    host = QWidget()
    host.resize(400, 300)
    host.move(40, 50)
    host.show()
    overlay = frame_overlay.FrameOverlay(host, Path("a.mp4"), Path("b.mp4"), 1.0, "ffmpeg")
    overlay.show()
    qapp.processEvents()
    try:
        screen = host.screen() or QApplication.primaryScreen()
        assert overlay.geometry() == screen.geometry()
        host.move(120, 140)
        qapp.processEvents()
        assert overlay.geometry() == screen.geometry()
        host.resize(500, 360)
        qapp.processEvents()
        assert overlay.geometry() == screen.geometry()
    finally:
        overlay.close()
        host.close()


def test_destroying_the_host_closes_the_overlay(qapp, tmp_path, monkeypatch):
    png = _png(tmp_path)
    monkeypatch.setattr(frame_overlay, "extract_frame_png", lambda *args, **kwargs: png)
    host = QWidget()
    host.resize(400, 300)
    host.show()
    overlay = frame_overlay.FrameOverlay(host, Path("a.mp4"), Path("b.mp4"), 1.0, "ffmpeg")
    overlay.show()
    qapp.processEvents()
    host.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not overlay.isVisible()
    qapp.processEvents()


def test_keys_sent_to_the_host_are_handled_by_the_overlay(qapp, tmp_path, monkeypatch):
    png = _png(tmp_path)
    monkeypatch.setattr(frame_overlay, "extract_frame_png", lambda *args, **kwargs: png)
    seen: list[int] = []

    class Host(QWidget):
        @override
        def keyPressEvent(self, event):
            seen.append(event.key())

    host = Host()
    host.resize(400, 300)
    host.show()
    overlay = frame_overlay.FrameOverlay(host, Path("a.mp4"), Path("b.mp4"), 1.0, "ffmpeg")
    overlay.show()
    qapp.processEvents()
    try:
        QTest.keyClick(host, Qt.Key.Key_F)
        assert seen == []
        assert overlay.isVisible()
        QTest.keyClick(host, Qt.Key.Key_Escape)
        assert not overlay.isVisible()
        assert seen == []
        qapp.processEvents()
    finally:
        host.close()
