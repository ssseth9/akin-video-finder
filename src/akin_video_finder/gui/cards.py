"""Review cards, labels, and related widgets for the scan GUI."""

import logging
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, override

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QMouseEvent, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from akin_video_finder.gui.formatting import (
    _file_metrics,
    _metric_text,
)
from akin_video_finder.gui.icons import icon as ui_icon
from akin_video_finder.gui.theme import (
    apply_button_role,
    button_style,
    font_px,
    tabular_font,
    token,
)
from akin_video_finder.gui.ui_utils import _reveal_in_explorer
from akin_video_finder.gui.widgets import (
    Badge,
    Keycap,
    KeyedButton,
)
from akin_video_finder.reporting.sheets import (
    SHEET_COLUMNS,
    SHEET_ROWS,
    contact_sheet_timestamps,
)

if TYPE_CHECKING:
    from akin_video_finder.gui.main_window import MainWindow

logger = logging.getLogger(__name__)

# Contact sheets render at 1280x540 (4x3 grid of 320x180 tiles);
# cards expand to fill the row but never upscale beyond native size
SHEET_ASPECT = 540 / 1280
SHEET_NATIVE_WIDTH = 1280
# Cap the image's fixed height — a transient huge card width during
# layout settling must not lock in a giant empty image area
SHEET_MAX_HEIGHT = 480


# A FileCard's maximum width: the sheet plus its margins and border. Two
# of them, the Compare panels' gap and the dialog's own side margins are
# what "both sheets side by side at native size" needs from the monitor.
CARD_MAX_WIDTH = SHEET_NATIVE_WIDTH + 20


class PairBox(QGroupBox):
    """A review pair's frame, carrying the comparison it shows.

    ``_pair_boxes`` used to be a list of anonymous frames, so the Compare
    dialog had no way to know which pair a scroll position pointed at: the
    boxes are built from the shown pairs but skip any whose file row is
    missing, so box *i* is not necessarily ``_shown_pairs()[i]``. Carrying
    the comparison on the frame makes "the pair in view" a lookup instead
    of a guess.
    """

    header_label: QLabel

    def __init__(self, comparison: dict[str, Any]) -> None:
        super().__init__()
        self.comparison = comparison


class ReviewToast(QFrame):
    """The short confirmation after one pair is hidden, with its way back.

    Hiding is permanent in the database, so the row disappears at once.
    The toast keeps the last dismissal reversible for a few seconds without
    deferring the write: Undo deletes the row again and lets the review
    rebuild from the candidates it already holds.  It floats over the page
    rather than taking a row in the layout, so the list does not shift when
    it comes and goes.
    """

    undo_requested = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("reviewToast")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            f"QFrame#reviewToast{{background:{token('surface_sunken')};"
            f"border:1px solid {token('border')};border-radius:7px;}}"
        )
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 6, 8, 6)
        row.setSpacing(9)
        tick = QLabel("✓")
        tick.setFont(font_px(11, 700))
        tick.setStyleSheet(f"color:{token('success_text')};border:none;")
        row.addWidget(tick)
        self._message = QLabel()
        self._message.setFont(font_px(12, 400))
        self._message.setStyleSheet(f"color:{token('text')};border:none;")
        row.addWidget(self._message)
        row.addSpacing(8)
        undo = QPushButton("Undo")
        undo.setFont(font_px(12, 600))
        undo.setCursor(Qt.CursorShape.PointingHandCursor)
        undo.setStyleSheet(
            f"QPushButton{{background:transparent;color:{token('accent_text')};"
            "border:none;padding:2px 4px;}"
            f"QPushButton:hover{{text-decoration:underline;}}"
            f"QPushButton:focus{{border:2px solid {token('focus')};border-radius:4px;}}"
        )
        undo.clicked.connect(self.undo_requested.emit)
        row.addWidget(undo)
        row.addWidget(Keycap("U"))
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide_toast)
        self.hide()
        parent.installEventFilter(self)

    def show_message(self, text: str) -> None:

        self._message.setText(text)
        self.adjustSize()
        self._reposition()
        self.show()
        self.raise_()
        self._timer.start(8000)

    def hide_toast(self) -> None:
        self._timer.stop()
        self.hide()

    def _reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        x = max(0, (parent.width() - self.width()) // 2)
        y = max(0, parent.height() - self.height() - 16)
        self.move(x, y)

    @override
    def eventFilter(self, source: QObject, event: QEvent) -> bool:
        if source is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self._reposition()
        return super().eventFilter(source, event)


class ElidedLabel(QLabel):
    """One line of text that elides, with the full text as its tooltip.

    A path is an identifier, not prose. Wrapped, a long one took three
    lines while its pair's took one, pushing that card's chips and buttons
    down two rows and leaving the two sides of the comparison visibly out
    of step. Eliding keeps the row one line high on every card, and the
    tooltip carries the whole string for when the middle matters too.
    """

    # Class-level default: a polish event can arrive before __init__ finishes
    _full_text = ""

    def __init__(self, text: str = "") -> None:
        super().__init__()
        # The elided text is only as wide as the label; without Ignored the
        # full text's width would become the card's minimum width
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    @override
    def setText(self, text: str) -> None:
        self._full_text = text
        self.setToolTip(text)
        self._apply_elide()

    def full_text(self) -> str:
        """The whole string, before elision."""
        return self._full_text

    @override
    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._apply_elide()

    @override
    def changeEvent(self, event: Any) -> None:
        super().changeEvent(event)
        # A stylesheet font arrives after construction, and eliding with the
        # old metrics would leave text too long for the label
        if event.type() == QEvent.Type.FontChange:
            self._apply_elide()

    def _elide_text(self, text: str, width: int) -> str:
        return self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, max(0, width))

    def _apply_elide(self) -> None:
        super().setText(self._elide_text(self._full_text, self.width()))


def _path_root(path: str) -> str:
    """The part of a path that identifies the volume: "E:\\", "\\\\srv\\share\\", "/"."""
    if path.startswith("\\\\"):
        parts = path.split("\\")
        return "\\".join(parts[:4]) + "\\" if len(parts) > 4 else path
    for sep in ("\\", "/"):
        if sep in path:
            head, _sep, _rest = path.partition(sep)
            return head + sep
    return ""


class PathLabel(ElidedLabel):
    """Elides a path's folders, never the file name.

    Plain middle-elision splits the string in half, which cuts the *start*
    of the file name — exactly what tells two files in the same folder
    apart. This keeps the volume and the whole name and turns the folders
    into a single ellipsis: "E:\\…\\clip.mp4". A name that cannot fit is
    elided in its own middle, so the extension survives.
    """

    @override
    def _elide_text(self, text: str, width: int) -> str:
        metrics = self.fontMetrics()
        if width <= 0 or metrics.horizontalAdvance(text) <= width:
            return text
        _head, sep, name = text.rpartition("\\")
        if not sep:
            _head, sep, name = text.rpartition("/")
        if not sep:
            return super()._elide_text(text, width)
        # The volume stays; the folders between it and the name become one
        # ellipsis. A root with no separator of its own gets dropped.
        root = _path_root(text)
        prefix = root if root and root.endswith(sep) else ""
        candidate = f"{prefix}…{sep}{name}"
        if metrics.horizontalAdvance(candidate) <= width:
            return candidate
        budget = width - metrics.horizontalAdvance(f"…{sep}")
        if budget > 0:
            elided = metrics.elidedText(name, Qt.TextElideMode.ElideMiddle, budget)
            return f"…{sep}{elided}"
        return super()._elide_text(text, width)


class ClickablePathLabel(PathLabel):
    """A path row that opens the file's folder, with a link cursor."""

    clicked = Signal()

    def __init__(self, text: str = "") -> None:
        super().__init__(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    @override
    def mousePressEvent(self, _event: Any) -> None:
        self.clicked.emit()


class ClickableElidedLabel(ElidedLabel):
    """A one-line elided label that opens the file's folder."""

    clicked = Signal()

    def __init__(self, text: str = "") -> None:
        super().__init__(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    @override
    def mousePressEvent(self, _event: Any) -> None:
        self.clicked.emit()


class SheetView(QLabel):
    """A contact sheet with a play affordance over its top-right corner.

    Clicking a tile asks the pair to show that moment at full size; the play
    button keeps the separate "open the video" action. Every tile is a real
    moment from the sheet, and the overlay maps it back through the shared
    timestamp helper, so a click never guesses from the tile's position.
    """

    tile_clicked = Signal(int)

    def __init__(self) -> None:
        super().__init__("rendering…")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setScaledContents(True)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(
            f"background:{token('sheet')};color:{token('text_muted')};border-radius:6px;"
        )
        self.setMinimumHeight(120)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # An icon-only control has no text to announce; the name says what
        # the click does, the description (set per card) says which file.
        self.setAccessibleName("Contact sheet")
        self.setAccessibleDescription("Click a frame to compare it at full size")
        self.play_button = QPushButton(self)
        self.play_button.setFixedSize(30, 30)
        self.play_button.setIcon(ui_icon("play", token("accent_fg"), 14))
        self.play_button.setIconSize(QSize(14, 14))
        self.play_button.setToolTip("Open in player")
        self.play_button.setAccessibleName("Open in player")
        self.play_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.play_button.setStyleSheet(
            "QPushButton {"
            "background:rgba(0,0,0,0.58);"
            "border:1px solid rgba(255,255,255,0.75);"
            "border-radius:15px;"
            "}"
            "QPushButton:hover {background:rgba(0,0,0,0.78);}"
            f"QPushButton:focus {{border:2px solid {token('focus')};}}"
        )
        self._full_pixmap = QPixmap()
        self._crop_top = False

    def set_sheet_pixmap(self, pixmap: QPixmap) -> None:
        """Keep the full sheet; compact mode shows only its first row."""
        self._full_pixmap = pixmap
        self._apply_sheet_pixmap()

    def set_compact_crop(self, enabled: bool) -> None:
        self._crop_top = bool(enabled)
        self._apply_sheet_pixmap()

    def clear_sheet(self) -> None:
        self._full_pixmap = QPixmap()
        super().clear()

    def _apply_sheet_pixmap(self) -> None:
        if self._full_pixmap.isNull():
            return
        if self._crop_top:
            height = max(1, self._full_pixmap.height() // 3)
            pixmap = self._full_pixmap.copy(0, 0, self._full_pixmap.width(), height)
        else:
            pixmap = self._full_pixmap
        super().setPixmap(pixmap)

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            width = max(1, self.width())
            height = max(1, self.height())
            column = min(
                SHEET_COLUMNS - 1,
                max(0, int(event.position().x() * SHEET_COLUMNS / width)),
            )
            row = min(
                SHEET_ROWS - 1,
                max(0, int(event.position().y() * SHEET_ROWS / height)),
            )
            self.tile_clicked.emit(row * SHEET_COLUMNS + column)
        event.accept()

    @override
    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self.play_button.move(max(0, self.width() - 38), 8)
        self.play_button.raise_()


class DropZone(QWidget):
    """Accepts dragged folders; Alt-drop marks them as exclusions."""

    paths_dropped = Signal(list)  # list[str]
    excludes_dropped = Signal(list)  # list[str]
    browse_requested = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptDrops(True)
        self.setMinimumHeight(132)
        self.setObjectName("dropZone")
        # A plain QWidget subclass does not paint its stylesheet background by
        # default, so the dashed rectangle never appeared.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setStyleSheet(
            f"QWidget#dropZone{{border:2px dashed {token('dropzone_border')};"
            f"border-radius:8px;background:{token('surface_sunken')};}}"
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)
        outer.setSpacing(0)
        outer.addStretch(1)
        icon_box = QLabel()
        icon_box.setFixedSize(34, 34)
        icon_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_box.setStyleSheet(f"background:{token('surface_raised')};border-radius:8px;")
        icon_box.setPixmap(ui_icon("folder", token("text_muted"), 18).pixmap(18, 18))
        outer.addWidget(icon_box, 0, Qt.AlignmentFlag.AlignHCenter)
        outer.addSpacing(8)
        title = QLabel("Drop folders here")
        title.setFont(font_px(13, 600))
        title.setStyleSheet(f"color:{token('dropzone_text')}")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(title, 0, Qt.AlignmentFlag.AlignHCenter)
        subtitle = QLabel(
            f'<a href="browse" style="color:{token("accent")};'
            'text-decoration:none">or browse for a folder</a>'
        )
        subtitle.setTextFormat(Qt.TextFormat.RichText)
        subtitle.setOpenExternalLinks(False)
        subtitle.setFont(font_px(11, 400))
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.linkActivated.connect(lambda _href: self.browse_requested.emit())
        outer.addWidget(subtitle, 0, Qt.AlignmentFlag.AlignHCenter)
        alt_widget = QWidget()
        alt_row = QHBoxLayout(alt_widget)
        alt_row.setContentsMargins(0, 0, 0, 0)
        alt_row.setSpacing(6)
        alt_row.addStretch(1)
        alt_row.addWidget(Keycap("Alt"))
        alt_caption = QLabel("while dropping excludes")
        alt_caption.setFont(font_px(11, 400))
        alt_caption.setStyleSheet(f"color:{token('text_muted')}")
        alt_row.addWidget(alt_caption)
        alt_row.addStretch(1)
        outer.addSpacing(4)
        outer.addWidget(alt_widget, 0)
        outer.addStretch(1)

    @override
    def dragEnterEvent(self, event: Any) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    @override
    def dropEvent(self, event: Any) -> None:
        dirs = [
            url.toLocalFile()
            for url in event.mimeData().urls()
            if url.isLocalFile() and Path(url.toLocalFile()).is_dir()
        ]
        if not dirs:
            return
        if event.modifiers() & Qt.KeyboardModifier.AltModifier:
            self.excludes_dropped.emit(dirs)
        else:
            self.paths_dropped.emit(dirs)


class FileCard(QFrame):
    """One file: sheet image, path, metrics, keeper/decision controls."""

    frame_requested = Signal(float)
    decision_changed = Signal(int, object, object)  # file id, previous, new

    def __init__(
        self,
        window: "MainWindow",
        file_row: dict[str, Any],
        probe: dict[str, Any] | None,
        peers: Sequence[tuple[dict[str, Any], dict[str, Any] | None]],
        recommend_remove: bool,
        reasons: list[str],
        tie_label: str | None = None,
        remove_key: str | None = None,
        compact: bool = False,
    ) -> None:
        super().__init__()
        self.main_window = window
        self.file_row = file_row
        self.peer_ids = [row["id"] for row, _p in peers if row["id"] != file_row["id"]]
        self.recommend_remove = recommend_remove
        self.tie_label = tie_label
        self.sheet_path: str | None = None
        self._sheet_requested = False
        self._decision: str | None = None
        self.setObjectName("fileCard")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet(
            f"QFrame#fileCard{{background:{token('surface')};"
            f"border:1px solid {token('border')};border-radius:8px;}}"
        )
        # Six metric chips include a millisecond duration, so the card needs
        # enough room for them without clipping; the review grid's minimum is
        # wider than this, and Compare lets each side grow to the sheet's
        # native width.
        self.setMinimumWidth(420)
        self.setMaximumWidth(CARD_MAX_WIDTH)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(7)
        self._card_layout = layout
        self._compact = False
        self._default_spacing = 7

        self.image_label = SheetView()
        self.image_label.tile_clicked.connect(self._show_frame)
        self.image_label.play_button.clicked.connect(self._open_file)
        # Name the file on the sheet and its play overlay: two cards side by
        # side otherwise offer two identical "Open in player" buttons.
        self._file_name = Path(file_row["original_path"]).name
        self.image_label.setAccessibleDescription(
            f"Click a frame to compare {self._file_name} at full size"
        )
        self.image_label.play_button.setAccessibleDescription(self._file_name)
        layout.addWidget(self.image_label)
        self.set_compact(compact)

        # The path is an identifier, not prose: the name owns the first line,
        # the folder the second, and both are clickable to reveal the file in
        # Explorer.  No separate link — the path itself is the affordance.
        path_block = QFrame()
        path_block.setObjectName("pathBlock")
        path_block.setStyleSheet(
            f"QFrame#pathBlock{{background:{token('surface_raised')};border-radius:5px;}}"
        )
        path_layout = QVBoxLayout(path_block)
        path_layout.setContentsMargins(7, 4, 7, 4)
        path_layout.setSpacing(0)
        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(6)
        self.name_label = ClickableElidedLabel(Path(file_row["original_path"]).name)
        self.name_label.setFont(font_px(13, 600))
        self.name_label.setStyleSheet(f"color:{token('text')}")
        self.name_label.clicked.connect(self._reveal_file)
        name_row.addWidget(self.name_label, 1)
        path_layout.addLayout(name_row)
        self.folder_label = ClickablePathLabel(str(Path(file_row["original_path"]).parent))
        self.folder_label.setFont(font_px(11, 400))
        self.folder_label.setStyleSheet(f"color:{token('text_muted')}")
        self.folder_label.clicked.connect(self._reveal_file)
        self.folder_label.setToolTip(file_row["original_path"])
        self.path_label = self.folder_label
        path_layout.addWidget(self.folder_label)
        layout.addWidget(path_block)

        metrics = _file_metrics(file_row, probe)
        texts = _metric_text(file_row, probe)
        peer_metrics = [_file_metrics(row, p) for row, p in peers]
        # One fixed-height strip holds the metrics and their verdict badge:
        # they are the card's at-a-glance line and read left to right. The
        # fixed height keeps a badge appearing on one copy from moving its
        # buttons out of line with the peer's.
        self.metrics_strip = QWidget()
        self.metrics_strip.setFixedHeight(20)
        metrics_row = QHBoxLayout(self.metrics_strip)
        metrics_row.setContentsMargins(0, 0, 0, 0)
        metrics_row.setSpacing(4)
        chip_base = "padding:1px 6px;border-radius:3px;font-size:10px;"
        chip_neutral = (
            f"{chip_base}background:{token('badge_neutral_bg')};color:{token('text_secondary')};"
        )
        chip_best = (
            f"{chip_base}background:{token('success_soft')};"
            f"color:{token('success')};font-weight:600;"
        )
        for key, text in texts.items():
            values = [pm[key] for pm in peer_metrics]
            # Size is never "better": a larger copy can be a bloated encode.
            best = key != "size" and len(set(values)) > 1 and metrics[key] == max(values)
            chip = QLabel(f"▲ {text}" if best else text)
            chip.setObjectName("metricChip")
            chip.setFont(tabular_font(font_px(10, 600 if best else 400)))
            chip.setStyleSheet(chip_best if best else chip_neutral)
            # Each chip keeps its own width: stretched chips read as
            # separate columns, and the minimum width below is measured
            # from this strip so the row cannot be squeezed
            chip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            metrics_row.addWidget(chip)
        metrics_row.addStretch(1)
        self.recommendation_badge = Badge("★ Recommended to remove", "recommended_remove")
        self.tie_badge = Badge(tie_label or "", "neutral")
        self.kept_badge = Badge("✓ Kept", "kept")
        self.remove_badge = Badge("Remove", "remove")
        badges = (
            self.recommendation_badge,
            self.tie_badge,
            self.kept_badge,
            self.remove_badge,
        )
        for badge in badges:
            metrics_row.addWidget(badge)
            badge.hide()
        layout.addWidget(self.metrics_strip)
        widest_badge = max(badge.sizeHint().width() for badge in badges)
        self.setMinimumWidth(max(420, metrics_row.minimumSize().width() + widest_badge + 8))

        if reasons:
            self.setToolTip("\n".join(reasons))
        if file_row.get("is_symlink"):
            link = QLabel(f"<i>symlink → {file_row.get('link_target') or '?'}</i>")
            link.setFont(font_px(11, 400))
            link.setWordWrap(True)
            link.setStyleSheet(f"color:{token('text_muted')};")
            layout.addWidget(link)

        # Stretch above the buttons so they align at the card bottom
        layout.addStretch(1)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        # A shortcut only exists on the Compare pair; Results shows the plain
        # button. Both faces are semibold so the mark reads as an action, not
        # as an empty bar under the metrics.
        if remove_key:
            self.remove_button: QPushButton = KeyedButton(
                "Mark for removal", remove_key, "right", "secondary"
            )
            self.remove_button.setStyleSheet(
                button_style("secondary").replace("padding:6px 14px;", "padding:0px;")
                + f"QPushButton:checked{{background:{token('danger_soft')};"
                f"border-color:{token('danger')};}}"
            )
        else:
            self.remove_button = QPushButton("Mark for removal")
            apply_button_role(self.remove_button, "secondary")
            self.remove_button.setStyleSheet(
                button_style("secondary")
                + "QPushButton{font-weight:600;}"
                + f"QPushButton:checked{{background:{token('danger_soft')};"
                f"border-color:{token('danger')};color:{token('danger')};}}"
            )
        self.remove_button.setCheckable(True)
        self.remove_button.setAccessibleName(f"Mark {self._file_name} for removal")
        self.remove_button.setAccessibleDescription("Marks this copy for removal only")
        buttons.addWidget(self.remove_button, 1)
        # A double-click used to send two clicked signals, so the second one
        # undid the decision the first had just made. Consuming the dblclick
        # event leaves the deliberate second click (undo) alone.
        self.remove_button.installEventFilter(self)
        self.remove_button.clicked.connect(lambda: self._toggle("remove"))
        layout.addLayout(buttons)

        self.set_decision(window.decisions.get(file_row["id"]) or None)

    def ensure_sheet(self) -> None:
        """Request the contact sheet once — safe to call repeatedly."""
        if self._sheet_requested:
            return
        self._sheet_requested = True
        try:
            source_row = self.main_window._sheet_source_row(self.file_row)
            self.main_window.sheet_loader.request(
                source_row, self.main_window._duration(source_row["id"])
            )
        except Exception:
            # A failure here would leave the card on 'rendering…'
            # forever — log it and show the placeholder instead
            logger.exception(f"Sheet request failed for {self.file_row.get('original_path')}")
            self.set_sheet_failed()

    def retry_sheet(self) -> None:
        """Allow a sheet request again after the renderer was repaired."""
        self._sheet_requested = False
        self.ensure_sheet()

    @override
    def paintEvent(self, event: Any) -> None:
        super().paintEvent(event)
        self.ensure_sheet()

    def _open_file(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.file_row["original_path"]))

    def _show_frame(self, index: int) -> None:
        """Ask the pair to show this tile's real frame on both sides."""
        duration = self.main_window._duration(self.file_row["id"])
        timestamps = contact_sheet_timestamps(duration)
        if not timestamps:
            return
        timestamp = timestamps[max(0, min(index, len(timestamps) - 1))]
        self.frame_requested.emit(timestamp)

    def _reveal_file(self) -> None:
        """Open the file's folder with that row selected.

        The sheet's click already plays the video; the path row answers the
        other question — where on disk this copy lives. Explorer's ``/select``
        switch lands on the folder *with the file highlighted*, which is what
        a reviewer wants next (move, rename, look at its neighbours). A file
        that is gone opens its folder instead of selecting nothing.
        """
        _reveal_in_explorer(Path(self.file_row["original_path"]))

    def _toggle(self, decision: str) -> None:
        """A second click on the active button undoes the decision.

        The explicit Undo button is gone: clicking the button already in
        effect clears it.
        """
        self._decide(None if self._decision == decision else decision)

    def _decide(self, decision: str | None) -> None:
        """Apply the decision to this file only.

        No peer, no other pair, and no other copy is changed. A second click
        on the active button clears this file's decision through the same
        path. ``keep`` remains readable for decisions written by an older
        build, but the card no longer offers a button that writes it.
        """
        previous = self._decision
        self.main_window.apply_decision(self.file_row["id"], decision)
        if decision != previous:
            self.decision_changed.emit(self.file_row["id"], previous, decision)

    def set_decision(self, decision: str | None) -> None:
        self._decision = decision
        checked = decision == "remove"
        self.remove_button.setChecked(checked)
        label = "Undo mark" if checked else "Mark for removal"
        accessible = (
            f"Undo removal mark for {self._file_name}"
            if checked
            else f"Mark {self._file_name} for removal"
        )
        if isinstance(self.remove_button, KeyedButton):
            # The label carries its own colour, so QSS :checked cannot
            # recolour the face behind it.
            self.remove_button.set_label_text(label)
            self.remove_button.set_label_color(token("danger") if checked else token("text"))
        else:
            self.remove_button.setText(label)
        self.remove_button.setAccessibleName(accessible)
        self.remove_button.setAccessibleDescription(
            "Click again to clear the removal mark"
            if checked
            else "Marks this copy for removal only"
        )
        self.remove_button.setToolTip(
            "Click to clear the removal mark" if checked else "Mark this copy for removal"
        )
        pair_decided = decision is not None
        recommendation_visible = (
            bool(self.recommend_remove) and not self.tie_label and not pair_decided
        )
        tie_visible = bool(self.tie_label) and not pair_decided
        kept_visible = decision == "keep"
        remove_visible = decision == "remove"
        self.recommendation_badge.setText(
            "★ Recommended to remove" if recommendation_visible else ""
        )
        self.recommendation_badge.setVisible(recommendation_visible)
        self.tie_badge.setText(self.tie_label or "" if tie_visible else "")
        self.tie_badge.setVisible(tie_visible)
        self.kept_badge.setText("✓ Kept" if kept_visible else "")
        self.kept_badge.setVisible(kept_visible)
        self.remove_badge.setText("Remove" if remove_visible else "")
        self.remove_badge.setVisible(remove_visible)
        edge = (
            token("kept_edge")
            if decision == "keep"
            else token("remove_edge")
            if decision == "remove"
            else ""
        )
        border = f"border-left:3px solid {edge};" if edge else ""
        self.setStyleSheet(
            f"QFrame#fileCard{{background:{token('surface')};"
            f"border:1px solid {token('border')};{border}border-radius:8px;}}"
        )

    @override
    def eventFilter(self, watched: Any, event: Any) -> bool:
        """Swallow the double-click's second press on the decision button.

        A double-click delivered press/release/press/dblclick/release, so
        ``clicked`` fired twice and the card's own "second click undoes"
        rule cancelled the decision the reviewer had just made. Qt sends
        ``MouseButtonDblClick`` instead of that second press; consuming it
        means the button never goes down again, and a deliberate second
        click keeps working.
        """
        if event.type() == QEvent.Type.MouseButtonDblClick and watched is self.remove_button:
            event.accept()
            return True
        return super().eventFilter(watched, event)

    @override
    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        # The resize event already carries the card's final width. Setting the
        # height now keeps the card from painting at one size and visibly
        # snapping to another on the next event-loop pass — which is what made
        # the list jump when a filter rebuilt it.
        self._sync_image_height()

    def set_compact(self, enabled: bool) -> None:
        """Change card density in place; no rebuild and no sheet reload."""
        self._compact = bool(enabled)
        self.image_label.set_compact_crop(self._compact)
        self._card_layout.setSpacing(4 if self._compact else self._default_spacing)
        self._sync_image_height()

    def _sync_image_height(self) -> None:
        try:
            card_layout = self.layout()
        except RuntimeError:
            return  # singleShot fired after the card was deleted
        if card_layout is None:
            return
        m = card_layout.contentsMargins()
        width = max(0, self.width() - m.left() - m.right())
        if self._compact:
            # One contact-sheet row: keep the crop's own aspect so the tiles
            # are not squashed into the shorter card.
            self.image_label.setFixedHeight(max(70, int(width * (SHEET_ASPECT / SHEET_ROWS))))
            return
        self.image_label.setFixedHeight(min(int(width * SHEET_ASPECT), SHEET_MAX_HEIGHT))

    def set_sheet_from_cache(self, path: str) -> None:
        """Show an already-rendered sheet, before this card's first paint.

        Without this the first paint draws the placeholder even on a
        cache hit — a one-frame black flash on every Compare pair change,
        at the placeholder's height rather than the sheet's.
        """
        self._sheet_requested = True
        self.set_sheet(path)

    def set_sheet(self, path: str) -> None:
        if path == self.sheet_path:
            return  # already showing this sheet — decoding it again is waste
        pixmap = QPixmap(path)
        if pixmap.isNull():
            # Corrupt/truncated cache file — drop it so a later paint
            # re-renders, and don't leave the card on 'rendering…'.
            # Clear the request flag too, or ensure_sheet() keeps returning
            # early and the retry never happens.
            Path(path).unlink(missing_ok=True)
            self._sheet_requested = False
            self.set_sheet_failed()
            return
        self.sheet_path = path
        self.image_label.set_sheet_pixmap(pixmap)
        self.image_label.setText("")

    def set_sheet_failed(self) -> None:
        self.image_label.clear_sheet()
        self.image_label.setText("no preview")
