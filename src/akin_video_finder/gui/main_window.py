"""Main window shell: state, appearance rebuild, events, and layout."""

from __future__ import annotations

import contextlib
import logging
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any, override

from PySide6.QtCore import QEvent, QPoint, QRect, QTimer
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from akin_video_finder import __version__
from akin_video_finder.configuration.models import Config
from akin_video_finder.gui import review_page
from akin_video_finder.gui.cards import FileCard
from akin_video_finder.gui.layouts import TwoRowBar
from akin_video_finder.gui.resources import _app_icon, _build_id
from akin_video_finder.gui.review_data import _ReviewDataMixin
from akin_video_finder.gui.review_page import _ReviewPageMixin
from akin_video_finder.gui.scan_log import _LogEntry
from akin_video_finder.gui.scan_page import _ScanPageMixin
from akin_video_finder.gui.scan_run import ScanWorker, _ScanRunMixin
from akin_video_finder.gui.sheet_loader import SheetLoader
from akin_video_finder.gui.startup import _apply_appearance
from akin_video_finder.gui.theme import token
from akin_video_finder.gui.tool_setup import VideoToolSetupDialog
from akin_video_finder.gui.tools_page import _ToolsPageMixin
from akin_video_finder.infrastructure.video_tools import VideoToolHealth
from akin_video_finder.infrastructure.windows_platform import taskbar_edge_and_thickness
from akin_video_finder.persistence.repository import DatabaseRepository

logger = logging.getLogger(__name__)

# The top-level window currently shown. A live appearance change builds its
# replacement before the old window closes, and this keeps the new Python
# object alive while the old one is deleted. `run_gui` owns the first one.
_ACTIVE_WINDOW: Any = None


# The taskbar sits below the window's bottom edge. The other edges never
# cover the bottom strip, so only this one earns an inset.
_TASKBAR_EDGE_BOTTOM = 3

# The window starts maximized; its normal geometry is what a restore uses.
# Capping it to the work area keeps a restored window from landing with its
# bottom strip under the taskbar, and the margin keeps the frame off the
# screen edges.
_WINDOW_START_WIDTH = 1500
_WINDOW_START_HEIGHT = 900
_WINDOW_START_MARGIN = 24
# The Results toolbar and pair header fit on one row at and above this width.
_REVIEW_WIDE_MIN_WIDTH = 1300


def _bottom_taskbar_inset(
    window: QRect,
    *,
    available: QRect,
    full: QRect,
    taskbar: tuple[int, int] | None,
    device_pixel_ratio: float,
) -> int:
    """Logical pixels of ``window`` hidden under the taskbar.

    ``window`` is the client area in global logical coordinates. A reserved
    (always visible) taskbar shortens ``available``; an auto-hidden one does
    not, so its measured thickness is used instead — Qt sees the whole
    screen then, and a maximized window paints under the bar when it slides
    in. Returns 0 when the taskbar is elsewhere or the window is clear.
    """
    if available.bottom() < full.bottom():
        taskbar_top = available.bottom() + 1
    elif taskbar is not None and taskbar[0] == _TASKBAR_EDGE_BOTTOM:
        scale = device_pixel_ratio if device_pixel_ratio > 0 else 1.0
        taskbar_top = full.bottom() + 1 - math.ceil(taskbar[1] / scale)
    else:
        return 0
    return max(0, window.bottom() + 1 - taskbar_top)


class MainWindow(
    QMainWindow,
    _ReviewDataMixin,
    _ReviewPageMixin,
    _ScanPageMixin,
    _ScanRunMixin,
    _ToolsPageMixin,
):
    """Review browser: exact groups, perceptual groups, pairs, scan tab."""

    # Folder-table columns. Named because a shifted index would silently
    # write a checkbox into the path column (and drop the folder on save).
    _COL_KIND = 0
    _COL_PATH = 1
    _COL_SUB = 2
    _COL_EXCL = 3
    _COL_DEL = 4

    def __init__(
        self,
        config: Config,
        repository: DatabaseRepository,
        config_path: Path,
        *,
        defer_review: bool = False,
    ) -> None:
        super().__init__()
        self.config = config
        self.config_path = config_path
        self.repository = repository
        self.scan_id = 0
        self.decisions: dict[int, str] = {}
        self._loading_settings = False
        # One file can appear in several pairs — every occurrence is its
        # own FileCard, so map id → all instances
        self.cards: dict[int, list[FileCard]] = {}
        # Result-view state must exist before the first scan: the tabs and
        # toolbars are built at startup, when there is nothing to review
        self.all_pairs: list[dict[str, Any]] = []
        self.files: dict[int, dict[str, Any]] = {}
        self.probes: dict[int, dict[str, Any] | None] = {}
        # Ignore state, filled by reload_data: pairs of paths the user
        # dismissed, the same decisions as pairs of content keys, the
        # content key of each file in a pair, and the reason each gathered
        # dismissal recorded (None for rows hidden before reasons existed)
        self.dismissed: set[tuple[str, str]] = set()
        self.dismiss_reasons: dict[tuple[str, str], str | None] = {}
        self.dismissed_content: set[tuple[str, str]] = set()
        self.deleted_content_keys: set[str] = set()
        self.content_keys: dict[int, str] = {}
        self.exact_hashes: dict[int, str] = {}
        # Files already asked about for a content key, whether or not one
        # came back — see _content_pair_of
        self._content_key_checked: set[int] = set()
        self._pair_boxes: list[Any] = []
        self._pairs_hidden = 0
        # Pending remove marks, as the toolbar's Marked files button counts
        # them — kept here so _sync_review_controls can gate that button
        self._marked_count = 0
        self._result_sort = "match"
        self._result_hide_decided = False
        self._review_dirty = True
        self._review_built = False
        self._result_render_limit = review_page.RESULT_PAGE_SIZE
        self._result_total_shown = 0
        self._result_path_filter = ""
        self._result_min_match = 0
        self._result_max_match = 100
        self._result_compact = False
        self._review_compact = False
        self._pair_header_bars: list[TwoRowBar] = []
        self._pair_headers: list[QLabel] = []
        self._last_hide: tuple[str, str, tuple[str, str] | None] | None = None
        self._review_toolbar_bar: TwoRowBar | None = None
        self._result_filter_timer = QTimer(self)
        self._result_filter_timer.setSingleShot(True)
        self._result_filter_timer.setInterval(250)
        self._result_filter_timer.timeout.connect(self._refresh_result_pairs)
        self.scan_worker: ScanWorker | None = None
        self._pending_appearance: tuple[Config, bool] | None = None
        self._scan_active = False
        self._scan_paused = False
        self._scan_paused_at: float | None = None
        self._active_root: str | None = None
        # Scan-log state lives here, not in the widget: the text alone could
        # not be filtered, searched or saved, and the block cap ate the start
        # of a long scan's log. Every row is a record; the widget shows the
        # subset the filters allow.
        self._scan_log_records: list[_LogEntry] = []
        self._log_rendered: list[_LogEntry] = []
        self._last_picker_dir: str | None = None
        self._log_matching = 0
        self._phase_log: dict[str, Any] | None = None
        self._scan_started = 0.0
        # Progress state belongs to the window, not to the first scan — the
        # bar and the log are built at startup, before any scan exists
        self._last_phase: str | None = None
        self._progress_peak = 0.0
        self._progress_shown = 0.0
        # The last counted event's (phase, done, total): the timer repaints its
        # reading while no event arrives (see _BAR_REFRESH_SECONDS)
        self._bar_counts: tuple[str, int, int] | None = None
        self._bar_refresh_at = 0.0
        # Set by the Stop button and cleared when the scan ends. Between the
        # click and the boundary the engine reaches, the bar would otherwise
        # keep counting and predicting work that is about to be abandoned
        # (`context/scan-progress.md`, "A stop is a state, not a click")
        self._stopping = False
        # Set once the window is closing: handlers that would rebuild pages
        # or emit into deleted widgets return early
        self._closing = False
        self._video_tool_health: VideoToolHealth | None = None
        self._tool_dialog: VideoToolSetupDialog | None = None
        # The name on the bar's second line, and when it last changed: see
        # _CURRENT_NAME_SECONDS for why it is not repainted on every event
        self._current_file_text = ""
        self._current_file_at = 0.0
        build = _build_id()
        title = f"Akin Video Finder v{__version__}"
        if build:
            title += f" ({build})"
        self.setWindowTitle(title)
        # Same icon for the title bar, the taskbar and the Alt-Tab switcher;
        # the .ico carries every size so each one is drawn crisp rather than
        # scaled from a single bitmap
        self.setWindowIcon(_app_icon())
        # The normal geometry is what Restore returns to, so it must fit the
        # work area; a window taller than it puts the bottom strip behind the
        # taskbar. Logical pixels from the screen, not physical ones.
        screen = QApplication.primaryScreen()
        if screen is None:
            self.resize(_WINDOW_START_WIDTH, _WINDOW_START_HEIGHT)
        else:
            work = screen.availableGeometry()
            width = min(_WINDOW_START_WIDTH, max(320, work.width() - _WINDOW_START_MARGIN))
            height = min(_WINDOW_START_HEIGHT, max(240, work.height() - _WINDOW_START_MARGIN))
            self.resize(width, height)
            self.move(
                work.x() + (work.width() - width) // 2,
                work.y() + (work.height() - height) // 2,
            )

        sheets_dir = Path(config.reporting.output_directory) / "review" / "sheets"
        self.sheet_loader = SheetLoader(
            sheets_dir,
            config.matching.ffmpeg_path,
            # Sheet renders are light decode (single frames) — the seeks
            # parallelize fine across drives, so a larger pool roughly
            # doubles preview throughput on multi-drive libraries
            workers=min(2, config.matching.signature_workers),
        )
        self.sheet_loader.sheet_ready.connect(self._on_sheet_ready)
        self.sheet_loader.sheet_failed.connect(self._on_sheet_failed)
        self._preview_status = QLabel("")
        # The review's status strip is the bottom bar; the native QStatusBar
        # would be a second, empty chrome row below it.
        self.statusBar().setVisible(False)
        # Preview-phase state, set by _on_scan_finished for the sheets the
        # scan renders. Zero outside a scan, so a lazy render resolving on
        # its own can never drive the scan progress bar or steal the tab.
        self._preview_total = 0
        self._rendering_previews = False
        # Exact sheet paths this preview phase queued. Stale counts from
        # unrelated jobs must not advance or finish its progress bar.
        self._preview_paths: set[Path] = set()
        # A completed scan with previews to render chimes when the queue
        # drains, not while the sheets are still being drawn
        self._chime_when_previews_done = False
        # A page is only appended to Results once every sheet it will show
        # is the cache. The gate holds the ids still outstanding; a ready or
        # failed sheet releases its id, and the last one runs the callback.
        self._page_gate_ids: set[int] = set()
        self._page_gate_callback: Callable[[], None] | None = None
        self._page_gate_generation = 0
        self._show_more_button: QPushButton | None = None
        # Once the scan's first page has been fully drawn, every later page
        # rebuild (sort, filter, decision) is held until its sheets are ready.
        self._previews_ready_for_review = False
        self.sheet_loader.pending_changed.connect(self._on_pending_changed)
        # Debounced viewport sweep — requests sheets for cards that are
        # actually on screen. paintEvent alone proved unreliable: Qt can
        # suppress it when children fully cover the widget, leaving cards
        # stuck on 'rendering…' with no request ever reaching the pool
        self._sheet_sweep = QTimer(self)
        self._sheet_sweep.setSingleShot(True)
        self._sheet_sweep.setInterval(80)
        self._sheet_sweep.timeout.connect(self._request_visible_sheets)
        # Slow periodic re-sweep — catches missed triggers (tab shown after
        # the debounce fired, window resized into more columns) and keeps
        # cards from waiting on any single event arriving
        self._sheet_sweep_idle = QTimer(self)
        self._sheet_sweep_idle.setInterval(1500)
        self._sheet_sweep_idle.timeout.connect(self._request_visible_sheets)
        self._sheet_sweep_idle.start()

        central = QWidget()
        central_layout = QVBoxLayout(central)
        # Breathing room between the title bar and the tab strip: flush
        # against the frame the tabs read as part of the title bar
        central_layout.setContentsMargins(0, 8, 0, 0)
        central_layout.setSpacing(0)
        self.tabs = QTabWidget()
        # Full-bleed pages: no pane frame or inner stack margin — each page
        # supplies its own padding
        self.tabs.setDocumentMode(True)
        self.tabs.setStyleSheet(
            "QTabWidget::pane { border:none; padding:0; margin:0; top:0 }"
            "QTabWidget::tab-bar { left:8px }"
            "QTabBar::tab { background:transparent; border:none;"
            f"  color:{token('tab_text')};padding:6px 16px }}"
            f"QTabBar::tab:selected {{ background:{token('surface')};"
            f"  color:{token('text')};font-weight:600;"
            f"  border-bottom:2px solid {token('accent')};"
            "  border-top-left-radius:6px; border-top-right-radius:6px }"
            f"QTabBar::tab:hover:!selected {{ background:{token('overlay')};"
            f"  color:{token('text')} }}"
        )
        central_layout.addWidget(self.tabs, 1)
        for stack in self.tabs.findChildren(QStackedWidget):
            sl = stack.layout()
            if sl is not None:
                sl.setContentsMargins(0, 0, 0, 0)
            # The page background follows the window, not the button role:
            # using Button here is what left a dark strip around a light page.
            stack.setAutoFillBackground(True)
            stack.setBackgroundRole(QPalette.ColorRole.Window)
        # Bottom strip (status / scan / progress) filled by _build_scan_tab
        bottom = QWidget()
        bottom.setAutoFillBackground(True)
        bottom.setBackgroundRole(QPalette.ColorRole.Window)
        self._bottom_layout = QVBoxLayout(bottom)
        self._bottom_layout.setContentsMargins(12, 4, 12, 8)
        self._bottom_layout.setSpacing(6)
        central_layout.addWidget(bottom)
        self.setCentralWidget(central)
        self.settings_tab = self._build_settings_tab()
        self.tabs.addTab(self.settings_tab, "Tools")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self._build_scan_tab()
        self.tabs.setCurrentIndex(0)  # land on the Scan home tab
        self.reload_data(defer=defer_review)
        self._sync_scan_controls()
        QTimer.singleShot(0, self._initial_video_tool_check)

    def _is_busy(self) -> bool:
        """A scan or preview render owns work that a rebuild would throw away."""
        worker = getattr(self, "scan_worker", None)
        return bool(
            getattr(self, "_scan_active", False)
            or getattr(self, "_rendering_previews", False)
            or (worker is not None and worker.isRunning())
        )

    def _apply_new_appearance(self, new_config: Config, scale_changed: bool) -> None:
        """Switch theme and contrast in place, keeping the window state."""
        try:
            app_instance = QApplication.instance()
            if isinstance(app_instance, QApplication):
                _apply_appearance(app_instance, new_config)
            self._rebuild_for_appearance(new_config, scale_changed)
        except Exception as e:
            logger.exception("Live appearance change failed")
            QMessageBox.warning(
                self,
                "Appearance saved",
                "Akin saved the appearance but could not apply it live.\n\n"
                f"{type(e).__name__}: {e}\n\n"
                "Close and reopen the app to see the change.",
            )

    def _rebuild_for_appearance(self, new_config: Config, scale_changed: bool) -> None:
        state = self._appearance_state()
        message = "Appearance updated."
        if scale_changed:
            message += " Interface scale applies on the next start."
        replacement = MainWindow(new_config, self.repository, self.config_path, defer_review=True)
        replacement._restore_appearance_attributes(state)
        # Switch before showing so the first painted frame is already the tab
        # the user left, not a flash of the Scan page.
        replacement.tabs.setCurrentIndex(int(state["tab"]))
        screen = self.screen()
        if screen is not None:
            replacement.setScreen(screen)
        if state["maximized"]:
            replacement.showMaximized()
        else:
            replacement.restoreGeometry(state["geometry"])
            replacement.show()
        replacement.raise_()
        replacement.activateWindow()
        global _ACTIVE_WINDOW
        _ACTIVE_WINDOW = replacement
        QTimer.singleShot(0, lambda: replacement._finish_appearance_restore(state, message))
        self.close()
        self.deleteLater()

    def _appearance_state(self) -> dict[str, Any]:
        """Capture the view state a rebuilt window should keep."""
        state: dict[str, Any] = {
            "geometry": self.saveGeometry(),
            "maximized": self.isMaximized(),
            "tab": self.tabs.currentIndex(),
            "sort": getattr(self, "_result_sort", "match"),
            "hide_decided": getattr(self, "_result_hide_decided", False),
            "path_filter": getattr(self, "_result_path_filter", ""),
            "min_match": getattr(self, "_result_min_match", 0),
            "max_match": getattr(self, "_result_max_match", 100),
            "compact": getattr(self, "_result_compact", False),
            "render_limit": getattr(self, "_result_render_limit", review_page.RESULT_PAGE_SIZE),
            "scroll": 0,
            "log_scroll": 0,
            "log_records": list(getattr(self, "_scan_log_records", [])),
            "log_files": True,
            "log_errors": False,
            "log_filter": "",
        }
        # Prefer the controls' current values: a filter edit can be inside its
        # debounce when Apply is pressed, and the cached attribute would then
        # carry the previous value into the replacement window.
        sort_combo = getattr(self, "_sort_combo", None)
        if sort_combo is not None:
            with contextlib.suppress(RuntimeError):
                state["sort"] = sort_combo.currentData()
        hide_box = getattr(self, "_hide_decided_box", None)
        if hide_box is not None:
            with contextlib.suppress(RuntimeError):
                state["hide_decided"] = hide_box.isChecked()
        path_edit = getattr(self, "_path_filter", None)
        if path_edit is not None:
            with contextlib.suppress(RuntimeError):
                state["path_filter"] = path_edit.text()
        min_spin = getattr(self, "_min_match_spin", None)
        if min_spin is not None:
            with contextlib.suppress(RuntimeError):
                state["min_match"] = min_spin.value()
        max_spin = getattr(self, "_max_match_spin", None)
        if max_spin is not None:
            with contextlib.suppress(RuntimeError):
                state["max_match"] = max_spin.value()
        compact_box = getattr(self, "_compact_box", None)
        if compact_box is not None:
            with contextlib.suppress(RuntimeError):
                state["compact"] = compact_box.isChecked()
        scroll = getattr(self, "_result_scroll", None)
        if scroll is not None:
            with contextlib.suppress(RuntimeError):
                state["scroll"] = scroll.verticalScrollBar().value()
        log = getattr(self, "scan_log", None)
        if log is not None:
            with contextlib.suppress(RuntimeError):
                state["log_scroll"] = log.verticalScrollBar().value()
        for key, name in (("log_files", "_log_files_box"), ("log_errors", "_log_errors_box")):
            box = getattr(self, name, None)
            if box is not None:
                with contextlib.suppress(RuntimeError):
                    state[key] = box.isChecked()
        log_filter = getattr(self, "_log_filter", None)
        if log_filter is not None:
            with contextlib.suppress(RuntimeError):
                state["log_filter"] = log_filter.text()
        return state

    def _restore_appearance_attributes(self, state: dict[str, Any]) -> None:
        """Put the state that the build path reads before the page is made."""
        self._result_sort = state["sort"]
        self._result_hide_decided = bool(state["hide_decided"])
        self._result_path_filter = state["path_filter"]
        self._result_min_match = int(state["min_match"])
        self._result_max_match = int(state["max_match"])
        self._result_compact = bool(state["compact"])
        self._result_render_limit = int(state["render_limit"])
        self._scan_log_records = list(state["log_records"])
        self._log_files_box.setChecked(bool(state["log_files"]))
        self._log_errors_box.setChecked(bool(state["log_errors"]))
        self._log_filter.setText(state["log_filter"])
        self._render_log()

    def _finish_appearance_restore(self, state: dict[str, Any], message: str) -> None:
        """Restore scroll positions after the new window is shown."""
        scroll = getattr(self, "_result_scroll", None)
        if scroll is not None and state["scroll"]:

            def restore_result_scroll() -> None:
                with contextlib.suppress(RuntimeError):
                    scroll.verticalScrollBar().setValue(int(state["scroll"]))

            QTimer.singleShot(0, restore_result_scroll)
        log = getattr(self, "scan_log", None)
        if log is not None and state["log_scroll"]:

            def restore_log_scroll() -> None:
                with contextlib.suppress(RuntimeError):
                    log.verticalScrollBar().setValue(int(state["log_scroll"]))

            QTimer.singleShot(0, restore_log_scroll)
        self._show_status_message(message, 5000)

    def _apply_pending_appearance(self) -> None:
        if self._closing:
            return
        pending = self._pending_appearance
        if pending is None or self._is_busy():
            return
        self._pending_appearance = None
        new_config, scale_changed = pending
        self._apply_new_appearance(new_config, scale_changed)

    @override
    def changeEvent(self, event: Any) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._apply_bottom_taskbar_margin()

    @override
    def moveEvent(self, event: Any) -> None:
        super().moveEvent(event)
        self._apply_bottom_taskbar_margin()

    @override
    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._apply_bottom_taskbar_margin()
        self._update_scan_layout()
        self._update_review_layout()

    @override
    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        self._apply_bottom_taskbar_margin()
        self._update_scan_layout()
        self._update_review_layout()

    def _update_review_layout(self) -> None:
        """Stack the Results toolbar and pair headers on narrow windows."""
        bar = getattr(self, "_review_toolbar_bar", None)
        if bar is not None:
            margins = getattr(self, "_review_toolbar_margins", None)
            horizontal = margins.left() + margins.right() if margins is not None else 0
            needed = (
                bar._leading.sizeHint().width()
                + bar._trailing.sizeHint().width()
                + max(bar.grid.horizontalSpacing(), 0)
                + horizontal
            )
            compact = self.width() < needed
        else:
            compact = self.width() < _REVIEW_WIDE_MIN_WIDTH
        self._review_compact = compact
        if bar is not None:
            with contextlib.suppress(RuntimeError):
                bar.set_compact(compact)
        log_bar = getattr(self, "_log_toolbar_bar", None)
        if log_bar is not None:
            with contextlib.suppress(RuntimeError):
                log_bar.set_compact(compact)
        for bar in getattr(self, "_pair_header_bars", []):
            with contextlib.suppress(RuntimeError):
                bar.set_compact(compact)

    def _apply_bottom_taskbar_margin(self) -> None:
        """Keep the bottom of every page above the taskbar.

        The inset belongs on the central layout, not only the outer status
        strip: the scan log's progress panel and the tab pages sit above the
        strip and were still painted under the taskbar when the window was
        maximized over the full screen. It is the measured overlap, not a
        fixed guess: a 250 % display has a 61 logical px taskbar, so the old
        48 px left the Pause/Stop row's lower edge behind it, and a restored
        window sitting under the taskbar got no inset at all.
        """
        central = self.centralWidget()
        layout = central.layout() if central is not None else None
        if layout is None:
            return
        margins = layout.contentsMargins()
        bottom = self._bottom_taskbar_overlap()
        if margins.bottom() != bottom:
            # Only the bottom moves: the top margin is the gap between the
            # title bar and the tab strip and must survive the update.
            layout.setContentsMargins(margins.left(), margins.top(), margins.right(), bottom)

    def _bottom_taskbar_overlap(self) -> int:
        """How much of this window's client area sits under the taskbar."""
        if not self.isVisible():
            return 0
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return 0
        available = screen.availableGeometry()
        full = screen.geometry()
        # The shell reports one taskbar, the primary one; only use it where
        # it belongs, and only when the work area did not already reserve it.
        # Other monitors still get the reserved-work-area case.
        taskbar = None
        if screen is QApplication.primaryScreen() and available.bottom() == full.bottom():
            taskbar = taskbar_edge_and_thickness()
        return _bottom_taskbar_inset(
            QRect(self.mapToGlobal(QPoint(0, 0)), self.size()),
            available=available,
            full=full,
            taskbar=taskbar,
            device_pixel_ratio=screen.devicePixelRatio(),
        )

    def closeEvent(self, event: Any) -> None:
        """Stop the background work before the widgets go away.

        Closing mid-scan used to leave the scan thread and its executor
        running into interpreter shutdown ("cannot schedule new futures after
        interpreter shutdown"), and a preview finishing after the window was
        destroyed raised "Signal source has been deleted". Both are stopped
        here: the sheet loader drops its queue and stops emitting, and a
        running scan is cancelled and given a few seconds to reach a boundary.
        """
        if self._closing:
            event.accept()
            return
        self._closing = True
        for name in ("_sheet_sweep", "_sheet_sweep_idle", "_status_timer", "_progress_timer"):
            timer = getattr(self, name, None)
            if timer is not None:
                timer.stop()
        self.sheet_loader.shutdown()
        worker = self.scan_worker
        if worker is not None and worker.isRunning():
            worker.cancel()
            # Test doubles do not always expose QThread.wait; a real worker
            # gets the chance to reach a boundary before the window goes
            wait = getattr(worker, "wait", None)
            if callable(wait) and not wait(15_000):
                logger.warning("Scan did not stop within 15s; closing anyway")
        event.accept()
