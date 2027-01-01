"""Full-screen frame overlay for the pair lightbox."""

import contextlib
import weakref
from pathlib import Path
from typing import Any, override

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QThread, Signal
from PySide6.QtGui import QColor, QImage, QKeyEvent, QMouseEvent, QPainter, QPixmap, QScreen
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from akin_video_finder.gui.theme import font_px
from akin_video_finder.gui.widgets import blurred_snapshot, paint_blurred_snapshot
from akin_video_finder.metadata.frames import extract_frame_png


class _FrameLoadThread(QThread):
    """Decode the two full-size frames without blocking the review window."""

    loaded = Signal(object, object, str)

    def __init__(
        self,
        left_path: Path,
        right_path: Path,
        timestamp: float,
        ffmpeg_path: str,
    ) -> None:
        super().__init__()
        self.left_path = left_path
        self.right_path = right_path
        self.timestamp = timestamp
        self.ffmpeg_path = ffmpeg_path

    def run(self) -> None:
        left_bytes = extract_frame_png(self.left_path, self.timestamp, self.ffmpeg_path)
        right_bytes = extract_frame_png(self.right_path, self.timestamp, self.ffmpeg_path)
        left_image = QImage.fromData(left_bytes) if left_bytes else QImage()
        right_image = QImage.fromData(right_bytes) if right_bytes else QImage()
        if left_image.isNull() or right_image.isNull():
            error = "Could not decode one of the frames"
        else:
            error = ""
        self.loaded.emit(left_image, right_image, error)


# Frame decoders that are still running. The overlay is delete-on-close, so
# closing it while ffmpeg is still decoding used to take the QThread down with
# the overlay; Qt then aborts with "QThread: Destroyed while thread is still
# running". The set owns the loader until its finished signal, independent of
# the overlay's lifetime.
_FRAME_LOADERS: set[_FrameLoadThread] = set()


def _release_frame_loader(loader: _FrameLoadThread) -> None:
    _FRAME_LOADERS.discard(loader)
    loader.deleteLater()


def _close_overlay_when_host_dies(reference: Any) -> None:
    overlay = reference()
    if overlay is not None and shiboken6.isValid(overlay):
        overlay._host = None
        overlay.close()


class FrameOverlay(QWidget):
    """Borderless side-by-side view of one real frame from both files.

    The overlay is deliberately not a player: it opens at the clicked sheet
    timestamp, keeps both sides at the same zoom, and closes when a left
    click lands outside both pictures, on a right click anywhere, on Escape,
    or on the corner X. On a picture the left button pans instead. It writes
    nothing and changes no review decision.

    It is its own full-screen top-level window above the window it covers, not
    a child of it: an owned tool window is clipped to its parent and disappears
    behind it while the parent is moved. It paints a blurred screen snapshot
    itself, so the window is opaque and takes every click instead of passing
    clicks through to the window underneath.
    """

    def __init__(
        self,
        host: QWidget,
        left_path: Path,
        right_path: Path,
        timestamp: float,
        ffmpeg_path: str,
        cover: QWidget | None = None,
    ) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setAutoFillBackground(False)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        # The cursor follows the pictures: a hand over a frame (drag to pan),
        # the arrow over the background (a left click there closes).
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Full-size frame comparison")
        self.left_path = left_path
        self.right_path = right_path
        self.timestamp = timestamp
        self._left_image = QImage()
        self._right_image = QImage()
        self._error = "Loading frames…"
        self._zoom = 1.0
        self._pan = QPoint(0, 0)
        self._dragging = False
        self._last_drag = QPoint()
        self._host: QWidget | None = host.window()
        self._cover: QWidget | None = cover.window() if cover is not None else None
        self._screen: QScreen | None = None
        self._backdrop: QPixmap | None = None
        self.close_button = QPushButton("✕", self)
        self.close_button.setFixedSize(28, 28)
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.setAccessibleName("Close frame comparison")
        self.close_button.setStyleSheet(
            "QPushButton {background:rgba(0,0,0,0.55);color:white;"
            "border:1px solid rgba(255,255,255,0.55);border-radius:14px;"
            "font-size:15px;padding:0;}"
            "QPushButton:hover {background:rgba(0,0,0,0.8);}"
        )
        self.close_button.clicked.connect(self.close)
        if self._host is not None:
            self._host.installEventFilter(self)
            reference = weakref.ref(self)
            self._host.destroyed.connect(
                lambda _obj=None, ref=reference: _close_overlay_when_host_dies(ref)
            )
        if self._cover is not None:
            self._cover.installEventFilter(self)
            cover_reference = weakref.ref(self)
            self._cover.destroyed.connect(
                lambda _obj=None, ref=cover_reference: _close_overlay_when_host_dies(ref)
            )
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        _FRAME_OVERLAYS.add(self)
        self._loader = _FrameLoadThread(left_path, right_path, timestamp, ffmpeg_path)
        _FRAME_LOADERS.add(self._loader)
        self._loader.loaded.connect(self._on_loaded)
        self._loader.finished.connect(lambda loader=self._loader: _release_frame_loader(loader))
        self._loader.start()

    @override
    def showEvent(self, event: Any) -> None:
        self._cover_screen()
        self._refresh_backdrop()
        super().showEvent(event)
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    @override
    def closeEvent(self, event: Any) -> None:
        _FRAME_OVERLAYS.discard(self)
        for watched in (self._host, self._cover):
            if watched is not None:
                with contextlib.suppress(RuntimeError):
                    watched.removeEventFilter(self)
        app = QApplication.instance()
        if app is not None:
            with contextlib.suppress(RuntimeError):
                app.removeEventFilter(self)
        super().closeEvent(event)

    @override
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            self.isVisible()
            and isinstance(watched, QWidget)
            and watched.window() is not self
            and isinstance(event, QKeyEvent)
            and event.type() in (QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride)
        ):
            if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.close()
            return True
        if watched is self._host or watched is self._cover:
            kind = event.type()
            if kind == QEvent.Type.Hide or (
                kind == QEvent.Type.WindowStateChange and watched.isMinimized()
            ):
                self.close()
        return super().eventFilter(watched, event)

    def _cover_screen(self) -> None:
        host = self._host
        screen = host.screen() if host is not None else None
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is None:
            return
        self._screen = screen
        self.setGeometry(screen.geometry())
        self._place_close_button()

    def _refresh_backdrop(self) -> None:
        host = self._host
        self._backdrop = blurred_snapshot(host) if host is not None else None
        self.update()

    @override
    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._place_close_button()

    def _place_close_button(self) -> None:
        self.close_button.move(max(4, self.width() - 38), 8)
        self.close_button.raise_()

    def _on_loaded(self, left: QImage, right: QImage, error: str) -> None:
        self._left_image = left
        self._right_image = right
        self._error = error
        self.update()

    def _layout_frames(self) -> list[tuple[QRect, QRect, QImage]]:
        """Each pane and the frame drawn in it, as (pane, target, image).

        The target is clipped to its pane when drawn, so a zoomed picture
        extends past the pane and only its visible part answers the mouse.
        """
        width = self.width()
        height = self.height()
        margin = 8
        pane_width = max(1, (width - margin * 3) / 2)
        pane_height = max(1, height - margin * 2)
        panes = (
            (QRect(margin, margin, int(pane_width), int(pane_height)), self._left_image),
            (
                QRect(
                    int(margin * 2 + pane_width),
                    margin,
                    int(pane_width),
                    int(pane_height),
                ),
                self._right_image,
            ),
        )
        frames: list[tuple[QRect, QRect, QImage]] = []
        for pane, image in panes:
            if image.isNull():
                continue
            fit = min(pane.width() / image.width(), pane.height() / image.height())
            scale = max(0.01, fit * self._zoom)
            target_width = max(1, int(image.width() * scale))
            target_height = max(1, int(image.height() * scale))
            target = QRect(
                pane.x() + (pane.width() - target_width) // 2 + self._pan.x(),
                pane.y() + (pane.height() - target_height) // 2 + self._pan.y(),
                target_width,
                target_height,
            )
            frames.append((pane, target, image))
        return frames

    def _frame_contains(self, point: QPoint) -> bool:
        """Whether ``point`` lands on a visible part of either picture."""
        return any(
            target.intersected(pane).contains(point)
            for pane, target, _image in self._layout_frames()
        )

    def _update_cursor(self, point: QPoint) -> None:
        self.setCursor(
            Qt.CursorShape.OpenHandCursor
            if self._frame_contains(point)
            else Qt.CursorShape.ArrowCursor
        )

    @override
    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        paint_blurred_snapshot(painter, self, self._backdrop)
        if self._left_image.isNull() or self._right_image.isNull():
            painter.setPen(QColor(255, 255, 255))
            painter.setFont(font_px(13, 500))
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignCenter,
                self._error or "Loading…",
            )
            return
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        for pane, target, image in self._layout_frames():
            painter.save()
            painter.setClipRect(pane)
            painter.drawImage(target, image)
            painter.restore()

    @override
    def wheelEvent(self, event: Any) -> None:
        delta = event.angleDelta().y()
        if delta:
            self._zoom = max(0.25, min(8.0, self._zoom * (1.15 ** (delta / 120.0))))
            self.update()
        event.accept()

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.close()
        elif event.button() == Qt.MouseButton.LeftButton:
            point = event.position().toPoint()
            # Outside the pictures the left button is the lightbox's close:
            # there is nothing there to drag, so the hand and the dismissal
            # never contend for the same click.
            if not self._frame_contains(point):
                self.close()
                event.accept()
                return
            self._dragging = True
            self._last_drag = point
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        event.accept()

    @override
    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            current = event.position().toPoint()
            self._pan += current - self._last_drag
            self._last_drag = current
            self.update()
        else:
            self._update_cursor(event.position().toPoint())
        event.accept()

    @override
    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._update_cursor(event.position().toPoint())
        event.accept()

    @override
    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)


# Open overlays stay referenced here: an unparented top-level QWidget is owned
# by its Python wrapper, so the caller's local reference would otherwise
# destroy the window as soon as _open_pair_frame returns.
_FRAME_OVERLAYS: set[FrameOverlay] = set()
