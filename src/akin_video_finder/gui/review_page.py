"""Review tab rendering, paging, and pair actions."""

from __future__ import annotations

import contextlib
import json
import logging
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from akin_video_finder.gui.cards import ElidedLabel, FileCard, PairBox, ReviewToast
from akin_video_finder.gui.compare_dialog import CompareDialog, _first_visible_box
from akin_video_finder.gui.dialogs import (
    _HIDDEN_MATCHES_BODY,
    ActionsDialog,
    HiddenPairsDialog,
    PairDetailsDialog,
)
from akin_video_finder.gui.formatting import (
    _CLASS_LABELS,
    _count,
    _dismiss_reason_text,
    _match_color,
    _with_alpha,
)
from akin_video_finder.gui.frame_overlay import FrameOverlay
from akin_video_finder.gui.icons import icon as ui_icon
from akin_video_finder.gui.layouts import CardGrid, FitWidthWidget, FlowLayout, TwoRowBar
from akin_video_finder.gui.theme import apply_button_role, font_px, tabular_font, token
from akin_video_finder.gui.ui_utils import _release_dialog
from akin_video_finder.gui.widgets import EmptyState
from akin_video_finder.gui.window_state import WindowStateMixin
from akin_video_finder.persistence.repository import (
    DISMISS_REASON_FALSE_POSITIVE,
    DISMISS_REASON_KEEP_DUPLICATES,
)
from akin_video_finder.reporting.sheets import sheet_name

logger = logging.getLogger(__name__)


# Cap the initial review render. A 1,949-pair page built every card before
# the window could appear; the first page is enough to work with, and filters
# or "Show more" reach the rest without a multi-minute startup.
RESULT_PAGE_SIZE = 50


class _ReviewPageMixin(WindowStateMixin):
    """Review tab rendering, paging, and pair actions."""

    def _export_report(self: Any) -> None:
        if not self.scan_id:
            QMessageBox.information(self, "No scan", "Run a scan first.")
            return
        path, selected = QFileDialog.getSaveFileName(
            self,
            "Export report",
            str(Path(self.config.reporting.output_directory) / "full-scan-report"),
            "JSON (*.json);;CSV (*.csv)",
        )
        if not path:
            return
        fmt = "csv" if path.lower().endswith(".csv") or "CSV" in selected else "json"
        if not path.lower().endswith((".json", ".csv")):
            path += f".{fmt}"
        from akin_video_finder.reporting.exporter import export_report

        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(
                export_report(self.repository, self.scan_id, fmt, self.config), encoding="utf-8"
            )
        except OSError as e:
            QMessageBox.warning(self, "Export failed", str(e))
            return
        except Exception as e:
            # An export is a file on disk that either exists or does not; a
            # malformed evidence row raised out of the handler with no
            # message at all, so the click looked ignored
            logger.exception("Report export failed")
            QMessageBox.warning(self, "Export failed", f"{type(e).__name__}: {e}")
            return
        QMessageBox.information(self, "Report exported", path)

    def _show_actions_dialog(self: Any) -> None:
        dialog = ActionsDialog(self)
        dialog.exec()
        _release_dialog(dialog)

    def _pair_in_view(self: Any) -> dict[str, Any] | None:
        """The pair whose frame is at the top of the visible review area.

        Opening Compare without this always started at pair 1, so a
        reviewer who had scrolled to a specific pair had to find it again
        by hand. The scroll area is looked up on the Result container
        rather than remembered, because the page is rebuilt on every
        filter change and a stored reference would go stale.
        """
        container = getattr(self, "_result_container", None)
        if container is None:
            return None
        scroll = container.findChild(QScrollArea)
        if scroll is None:
            return None
        content = scroll.widget()
        if content is None:
            return None
        spans: list[tuple[int, int]] = []
        boxes: list[PairBox] = []
        for box in self._pair_boxes:
            if not isinstance(box, PairBox):
                continue
            with contextlib.suppress(RuntimeError):
                top = box.mapTo(content, QPoint(0, 0)).y()
                spans.append((top, top + box.height()))
                boxes.append(box)
        index = _first_visible_box(
            spans, scroll.verticalScrollBar().value(), scroll.viewport().height()
        )
        if index is None:
            return None
        return boxes[index].comparison

    def _show_compare(self: Any) -> None:
        shown = self._shown_pairs()
        if not shown:
            return
        self._load_probes_for_pairs(shown)
        dialog = CompareDialog(self, start_pair=self._pair_in_view())
        # The dialog applies sort + hide-decided on top — open it only
        # when pairs actually remain
        if dialog.pairs:
            # Window-modal rather than application-modal: the frame overlay
            # is its own top-level window above this dialog, and an
            # application-modal dialog keeps it from taking focus.
            dialog.setWindowModality(Qt.WindowModality.WindowModal)
            dialog.exec()
        _release_dialog(dialog)

    def _show_hidden_pairs_dialog(self: Any) -> None:
        dialog = HiddenPairsDialog(self)
        dialog.exec()
        _release_dialog(dialog)
        self.reload_data()

    def _mark_review_dirty(self: Any) -> None:
        """Defer the results page until it is actually visible."""
        self._review_dirty = True
        if self.tabs.currentWidget() is getattr(self, "_result_container", None):
            self._ensure_review_built()

    def _ensure_review_built(self: Any) -> None:
        if self._review_built and not self._review_dirty:
            return
        if self._page_gate_callback is not None:
            return
        all_pairs = self._sorted_shown_pairs()
        pairs = all_pairs[: self._result_render_limit]
        self._load_probes_for_pairs(pairs)
        missing = [
            fid
            for fid in self._pair_file_ids(pairs)
            if self.files.get(fid) is not None and self._sheet_missing(self.files[fid])
        ]
        if missing:
            # First visit after a restart (or a cold cache): draw the page
            # only when every sheet it will show exists. The alternative is
            # a page full of "rendering…" cards, which the review must never
            # show.
            self._show_result_preparing()
            self._start_page_gate(missing, self._ensure_review_built)
            return
        self._rebuild_review_tabs()
        self._previews_ready_for_review = True

    def _show_result_preparing(self: Any) -> None:
        """A neutral wait in Results while its sheets are drawn."""
        self._clear_page_layout(self._result_layout)
        label = QLabel("Preparing previews…")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setFont(font_px(14, 500))
        label.setStyleSheet(f"color:{token('text_muted')}")
        self._result_layout.addStretch(1)
        self._result_layout.addWidget(label)
        self._result_layout.addStretch(1)

    def _refresh_result_pairs(self: Any) -> None:
        """Re-render only the pair list, keeping filter controls and focus."""
        layout = getattr(self, "_pair_list_layout", None)
        if layout is None:
            self._rebuild_review_tabs()
            return
        all_pairs = self._sorted_shown_pairs()
        self._result_total_shown = len(all_pairs)
        self._pairs_hidden = len(self.all_pairs) - len(all_pairs)
        pairs = all_pairs[: self._result_render_limit]
        self._cancel_page_gate()
        if self._previews_ready_for_review:
            missing = [
                fid
                for fid in self._pair_file_ids(pairs)
                if self.files.get(fid) is not None and self._sheet_missing(self.files[fid])
            ]
            if missing:
                # Keep the current page visible; replace it only when the
                # next view's sheets are done, so no "rendering…" card is
                # ever built into Results.
                self._start_page_gate(missing, self._refresh_result_pairs)
                return
        self._clear_page_layout(layout)
        self._pair_boxes = []
        self._pair_headers = []
        self._pair_header_bars = []
        self._last_hide = None
        toast = getattr(self, "_review_toast", None)
        if toast is not None:
            toast.hide_toast()
        self.cards = {}
        self._populate_pair_page(layout, all_pairs, pairs)
        self._update_review_progress()
        self._update_results_tab_text()
        self._sync_review_controls()
        self._update_savings(all_pairs)
        self._refresh_bar_text()
        self._update_review_layout()

    def _clear_page_layout(self: Any, layout: QLayout) -> None:
        """Remove old page widgets, hiding them before the deferred delete."""
        while item := layout.takeAt(0):
            if widget := item.widget():
                # deleteLater is deferred. Until the event loop runs, the old
                # page is still a visible child at its last geometry, so a
                # narrow window can show both toolbars side by side.
                widget.hide()
                widget.deleteLater()

    def _populate_pair_page(
        self: Any,
        layout: QVBoxLayout,
        all_pairs: list[dict[str, Any]],
        pairs: list[dict[str, Any]],
    ) -> None:
        """Fill a Result page with its empty state, pairs, and pager."""
        if not all_pairs:
            layout.addWidget(self._empty_result_hint())
        self._load_probes_for_pairs(all_pairs)
        self._add_pair_boxes(layout, pairs)
        self._add_show_more(layout, len(all_pairs), len(pairs))
        layout.addStretch(1)
        self._prefetch_next_page(all_pairs, len(pairs))

    # ----- tab construction ----------------------------------------------

    def _rebuild_review_tabs(self: Any) -> None:
        # Rebuild the Result page: one flat list of pairs, no groups.
        self._cancel_page_gate()
        self._clear_page_layout(self._result_layout)

        self._pair_boxes = []
        self._pair_headers = []
        self._pair_header_bars = []
        self._last_hide = None
        # Card instances are rebuilt below — dead wrappers would raise
        # RuntimeError in sheet/decision updates and kill the whole
        # signal loop for their file id
        self.cards = {}

        sort_key = getattr(self, "_result_sort", "match")
        hide_decided = getattr(self, "_result_hide_decided", False)

        container = FitWidthWidget()
        layout = QVBoxLayout(container)
        # The mockup insets the pair cards from the page edge and keeps one
        # card's gap to the next; without this the header band ran edge to
        # edge and read as a second toolbar rather than a card.
        layout.setContentsMargins(12, 10, 12, 14)
        layout.setSpacing(10)
        self._pair_list_layout = layout
        all_pairs = self._sorted_shown_pairs()
        self._result_total_shown = len(all_pairs)
        self._pairs_hidden = len(self.all_pairs) - len(all_pairs)
        pairs = all_pairs[: self._result_render_limit]
        self._populate_pair_page(layout, all_pairs, pairs)
        self._review_built = True
        self._review_dirty = False

        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        # A scrollbar that appears when a filter shortens the list changes the
        # viewport width, which changes every card's height and can make the
        # list visibly jump. Keep its lane reserved.
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(container)
        self._result_scroll = scroll
        # Toolbar above the scroll area holds review actions
        page = QWidget()
        # One subtle outline per card; the pair frame is the outer rounded
        # container and the two file cards sit inside it with their own fill.
        page.setStyleSheet(
            "QGroupBox { border:1px solid " + token("divider") + "; background:"
            f"{token('overlay')};"
            " border-radius:9px; margin-top:0; padding:0 }"
            "QScrollBar:vertical { width:8px; background:transparent; margin:0 }"
            f"QScrollBar::handle:vertical {{ background:{token('border')}; min-height:30px;"
            "  border-radius:4px }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {"
            "  height:0; border:none }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {"
            "  background:transparent }"
        )
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        toolbar = QVBoxLayout()
        toolbar.setContentsMargins(10, 8, 8, 6)
        toolbar.setSpacing(6)
        leading_widget = QWidget()
        leading_row = FlowLayout(leading_widget, spacing=8)
        actions_widget = QWidget()
        actions_row = FlowLayout(actions_widget, spacing=8)
        match_label = QLabel("Match")
        match_label.setFont(font_px(11, 400))
        match_label.setStyleSheet(f"color:{token('text_muted')}")
        leading_row.addWidget(match_label)
        self._min_match_spin = QSpinBox()
        self._min_match_spin.setRange(0, 100)
        self._min_match_spin.setValue(self._result_min_match)
        self._min_match_spin.setSuffix("%")
        self._min_match_spin.setAccessibleName("Minimum match percentage")
        leading_row.addWidget(self._min_match_spin)
        to_label = QLabel("to")
        to_label.setFont(font_px(11, 400))
        to_label.setStyleSheet(f"color:{token('text_muted')}")
        leading_row.addWidget(to_label)
        self._max_match_spin = QSpinBox()
        self._max_match_spin.setRange(0, 100)
        self._max_match_spin.setValue(self._result_max_match)
        self._max_match_spin.setSuffix("%")
        self._max_match_spin.setAccessibleName("Maximum match percentage")
        # The Windows 11 style on PySide6 6.11.2 asks for 111 px per range
        # field, 34 px more than Qt 6.12; the two empty stretches pushed the
        # toolbar onto a second row at 1536 when the savings range was long.
        # 96 px still shows "100%" and both steppers whole.
        for spin in (self._min_match_spin, self._max_match_spin):
            spin.setMaximumWidth(96)
        leading_row.addWidget(self._max_match_spin)
        self._min_match_spin.valueChanged.connect(self._on_result_filter_changed)
        self._max_match_spin.valueChanged.connect(self._on_result_filter_changed)
        path_label = QLabel("Path")
        path_label.setFont(font_px(11, 400))
        path_label.setStyleSheet(f"color:{token('text_muted')}")
        leading_row.addWidget(path_label)
        self._path_filter = QLineEdit(self._result_path_filter)
        self._path_filter.setPlaceholderText("Filter by path or file name")
        self._path_filter.setClearButtonEnabled(True)
        # 160 px shows the placeholder whole and leaves the toolbar room for
        # long savings ranges at 1536; the 240 px floor forced a second row.
        self._path_filter.setMinimumWidth(160)
        self._path_filter.setMaximumWidth(420)
        self._path_filter.setAccessibleName("Filter by path")
        self._path_filter.setStyleSheet(
            f"QLineEdit{{background:{token('surface_raised')};color:{token('text')};"
            f"border:1px solid {token('border')};border-radius:5px;padding:3px 6px;}}"
            f"QLineEdit:focus{{border-color:{token('focus')};}}"
        )
        path_label.setBuddy(self._path_filter)
        self._path_filter.textChanged.connect(self._on_result_filter_changed)
        leading_row.addWidget(self._path_filter)
        sort_label = QLabel("Sort by")
        sort_label.setFont(font_px(11, 400))
        sort_label.setStyleSheet(f"color:{token('text_muted')}")
        leading_row.addWidget(sort_label)
        self._sort_combo = QComboBox()
        self._sort_combo.addItem("Best match", "match")
        self._sort_combo.addItem("Largest files", "size")
        self._sort_combo.addItem("Largest savings", "savings")
        # The visible label is the control's name: a buddy also gives the
        # combo an accessible name, so it is not announced as a bare
        # "Best match, combo box" with no setting attached to it.
        sort_label.setBuddy(self._sort_combo)
        self._sort_combo.setAccessibleName("Sort by")
        self._sort_combo.setAccessibleDescription("Orders the pairs by confidence or by size")
        self._sort_combo.setStyleSheet(
            f"QComboBox{{background:{token('surface_raised')};color:{token('text')};"
            f"border:1px solid {token('border')};border-radius:5px;padding:2px 6px;}}"
            f"QComboBox QAbstractItemView{{background:{token('surface_raised')};"
            f"color:{token('text')};selection-background-color:{token('accent')};"
            f"selection-color:{token('accent_fg')};}}"
        )
        idx = self._sort_combo.findData(sort_key)
        self._sort_combo.setCurrentIndex(max(0, idx))
        self._sort_combo.currentIndexChanged.connect(self._on_result_view_changed)
        leading_row.addWidget(self._sort_combo)
        self._hide_decided_box = QCheckBox("Hide reviewed")
        self._hide_decided_box.setChecked(hide_decided)
        self._hide_decided_box.toggled.connect(self._on_result_view_changed)
        leading_row.addWidget(self._hide_decided_box)
        self._compact_box = QCheckBox("Compact rows")
        self._compact_box.setChecked(self._result_compact)
        self._compact_box.setToolTip("Shrink cards to the first contact-sheet row")
        self._compact_box.toggled.connect(self._on_compact_toggled)
        leading_row.addWidget(self._compact_box)
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setStyleSheet(f"color:{token('divider')};")
        leading_row.addWidget(divider)
        self._review_progress_label = QLabel()
        self._review_progress_label.setFont(tabular_font(font_px(11, 400)))
        self._review_progress_label.setStyleSheet(f"color:{token('text_muted')}")
        leading_row.addWidget(self._review_progress_label)
        self._savings_dot = QLabel()
        self._savings_dot.setFixedSize(6, 6)
        self._savings_dot.setStyleSheet(f"background:{token('success')};border-radius:3px;")
        actions_row.addWidget(self._savings_dot)
        self._savings_label = QLabel()
        self._savings_label.setFont(tabular_font(font_px(11, 400)))
        self._savings_label.setStyleSheet(f"color:{token('success_text')}")
        self._savings_label.setToolTip(
            "Rough estimate: what deleting the redundant copies would free if "
            "each set of duplicates keeps one copy — the one the app "
            "recommends. Files are counted once, so a film held in four "
            "copies counts three copies, not the six pairs it forms. The low "
            "end of the range counts only the pairs matched at 100 %; the "
            "high end treats every shown pair as a real duplicate."
        )
        actions_row.addWidget(self._savings_label)
        self._savings_info = QLabel()
        self._savings_info.setPixmap(ui_icon("info", token("text_muted"), 14).pixmap(14, 14))
        self._savings_info.setToolTip(self._savings_label.toolTip())
        actions_row.addWidget(self._savings_info)
        self._compare_button = QPushButton("Compare pairs")
        self._compare_button.setToolTip(
            "Side-by-side triage — arrow keys to move, 1/2 hide the pair, "
            "F/G toggle the left/right removal mark"
        )
        self._compare_button.clicked.connect(self._show_compare)
        apply_button_role(self._compare_button, "primary")
        actions_row.addWidget(self._compare_button)
        self._quarantine_button = QPushButton()
        self._quarantine_button.clicked.connect(self._show_actions_dialog)
        apply_button_role(self._quarantine_button, "secondary")
        actions_row.addWidget(self._quarantine_button)
        overflow = QToolButton()
        overflow.setText("⋯")
        overflow.setAccessibleName("More review actions")
        overflow.setToolTip("Bulk actions and hidden matches")
        overflow.setCursor(Qt.CursorShape.PointingHandCursor)
        overflow.setFixedSize(28, 27)
        overflow.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        overflow.setArrowType(Qt.ArrowType.NoArrow)
        overflow.setStyleSheet(
            f"QToolButton{{background:transparent;color:{token('text_secondary')};"
            "border:1px solid transparent;border-radius:6px;font-size:16px;padding:0;}"
            f"QToolButton:hover{{background:{token('surface_raised')};color:{token('text')};}}"
            f"QToolButton:focus{{border:2px solid {token('focus')};}}"
            f"QToolButton::menu-indicator{{image:none;width:0;}}"
        )
        menu = QMenu(overflow)
        menu.setStyleSheet(
            f"QMenu{{background:{token('surface_raised')};color:{token('text')};"
            f"border:1px solid {token('border')};padding:5px;}}"
            "QMenu::item{padding:6px 22px 6px 10px;border-radius:4px;}"
            f"QMenu::item:selected{{background:{token('surface')};}}"
            f"QMenu::separator{{height:1px;background:{token('divider')};margin:4px 6px;}}"
        )
        self._dismiss_all_action = QAction("Hide all matching…", menu)
        self._dismiss_all_action.setToolTip(
            "Hide every pair currently shown from this and future scans"
        )
        self._dismiss_all_action.triggered.connect(self._dismiss_all_shown)
        menu.addAction(self._dismiss_all_action)
        menu.addSeparator()
        hidden = menu.addAction("Review hidden matches…")
        hidden.triggered.connect(self._show_hidden_pairs_dialog)
        overflow.setMenu(menu)
        actions_row.addWidget(overflow)
        top_bar = TwoRowBar(leading_widget, actions_widget, spacing=8)
        top_bar.set_compact(self._review_compact)
        self._review_toolbar_bar = top_bar
        self._review_toolbar_margins = toolbar.contentsMargins()
        toolbar.addWidget(top_bar)
        page_layout.addLayout(toolbar)
        progress = QProgressBar()
        progress.setRange(0, 100)
        progress.setTextVisible(False)
        progress.setFixedHeight(2)
        progress.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        progress.setStyleSheet(
            "QProgressBar{background:"
            f"{token('overlay')};"
            "border:none;border-radius:1px;}"
            f"QProgressBar::chunk{{background:{token('accent')};border-radius:1px;}}"
        )
        page_layout.addWidget(progress)
        page_layout.addWidget(scroll, 1)
        self._result_layout.addWidget(page)
        self._review_progress = progress
        self._review_toast = ReviewToast(page)
        self._review_toast.undo_requested.connect(self._undo_last_hide)
        undo_shortcut = QShortcut(QKeySequence(Qt.Key.Key_U), page)
        undo_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        undo_shortcut.activated.connect(self._undo_last_hide)
        self._undo_shortcut = undo_shortcut
        self._update_quarantine_button()
        self._update_savings(all_pairs)
        self._update_review_progress()
        self._update_results_tab_text()
        scroll.verticalScrollBar().valueChanged.connect(lambda _v: self._sheet_sweep.start())
        self._sheet_sweep.start()
        self._update_review_layout()

    def _empty_result_hint(self: Any) -> QWidget:
        """Explain an empty Result page and give the way back.

        The page used to answer every empty case but the genuine first run
        with "Nothing to review — run a scan", including after a scan that
        found nothing, after every pair was hidden, and when "Hide reviewed"
        hid them all. Each case now names what is actually empty and offers
        the action that changes it — otherwise the reviewer is left
        re-running a finished scan.
        """
        candidates = getattr(self, "_candidates", [])
        if not self.scan_id:
            state = EmptyState(
                "magnifier",
                "Nothing to review",
                "Run a scan to look for duplicate videos in your folders.",
            )
            state.add_action("Go to Scan", "primary", self._go_to_scan)
            return state
        if not candidates:
            state = EmptyState(
                "magnifier",
                "No duplicates found",
                f"{_count(len(self.files), 'file')} checked — nothing looks like another copy.",
            )
            state.add_action("Go to Scan", "ghost", self._go_to_scan)
            return state
        if not self.all_pairs:
            hidden = len(candidates)
            reasons = [self._hidden_reason(c) for c in candidates]
            if reasons and all(r == DISMISS_REASON_FALSE_POSITIVE for r in reasons):
                # A pair marked a false positive is not a pair any more; the
                # page names what was hidden instead of calling it one
                title = (
                    "1 false positive is hidden"
                    if hidden == 1
                    else f"All {_count(hidden, 'false positive')} are hidden"
                )
            elif reasons and all(r == DISMISS_REASON_KEEP_DUPLICATES for r in reasons):
                title = (
                    "1 pair is hidden"
                    if hidden == 1
                    else f"All {_count(hidden, 'pair')} are hidden"
                )
            else:
                title = (
                    "1 match is hidden"
                    if hidden == 1
                    else f"All {_count(hidden, 'match', 'matches')} are hidden"
                )
            state = EmptyState(
                "magnifier",
                title,
                _HIDDEN_MATCHES_BODY,
            )
            state.add_action("Go to Scan", "primary", self._go_to_scan)
            state.add_action("Review hidden matches", "secondary", self._show_hidden_pairs_dialog)
            return state
        path_active = bool(self._result_path_filter.strip())
        range_active = self._result_min_match > 0 or self._result_max_match < 100
        if self._result_hide_decided and not path_active and not range_active:
            body = (
                f"Hide reviewed hides all {_count(len(self.all_pairs), 'pair')}. "
                "Show reviewed pairs to bring them back."
            )
            state = EmptyState("magnifier", "No pairs shown", body)
            state.add_action("Show reviewed pairs", "secondary", self._show_all_pairs)
        else:
            body = (
                f"Clear the path, match range, and Hide reviewed settings to show "
                f"all {_count(len(self.all_pairs), 'pair')}."
            )
            state = EmptyState("magnifier", "No pairs match the current filters", body)
            state.add_action("Clear filters", "primary", self._clear_result_filters)
        state.add_action("Go to Scan", "ghost", self._go_to_scan)
        return state

    def _clear_result_filters(self: Any) -> None:
        """Reset the path, match range, and Hide reviewed controls in one step."""
        self._min_match_spin.blockSignals(True)
        self._max_match_spin.blockSignals(True)
        self._path_filter.blockSignals(True)
        self._hide_decided_box.blockSignals(True)
        try:
            self._max_match_spin.setValue(100)
            self._min_match_spin.setValue(0)
            self._path_filter.clear()
            self._hide_decided_box.setChecked(False)
        finally:
            self._min_match_spin.blockSignals(False)
            self._max_match_spin.blockSignals(False)
            self._path_filter.blockSignals(False)
            self._hide_decided_box.blockSignals(False)
        self._result_path_filter = ""
        self._result_min_match = 0
        self._result_max_match = 100
        self._result_hide_decided = False
        self._result_render_limit = RESULT_PAGE_SIZE
        self._refresh_result_pairs()

    def _go_to_scan(self: Any) -> None:
        self.tabs.setCurrentWidget(self._scan_tab)

    def _show_all_pairs(self: Any) -> None:
        if getattr(self, "_hide_decided_box", None) is not None:
            self._hide_decided_box.setChecked(False)

    def _request_visible_sheets(self: Any) -> None:
        """Request sheets for cards intersecting the visible viewport."""
        if self.tabs.currentWidget() is not self._result_container:
            return
        sa = self._result_container.findChild(QScrollArea)
        if sa is None:
            return
        content = sa.widget()
        if content is None:
            return
        area = QRect(
            QPoint(sa.horizontalScrollBar().value(), sa.verticalScrollBar().value()),
            sa.viewport().size(),
        )
        asked = 0
        for card in content.findChildren(FileCard):
            if card._sheet_requested:
                continue
            r = QRect(card.mapTo(content, QPoint(0, 0)), card.size())
            if r.intersects(area):
                card.ensure_sheet()
                asked += 1
        if asked:
            logger.debug(f"sweep requested {asked} visible sheets")

    def _prefetch_result_sheets(self: Any) -> set[Path]:
        """Queue every sheet the first Results page will show.

        The review is paged now; warming every file in every pair would ask
        FFmpeg for thousands of exact-timestamp sheets before the first page
        is even on screen. The first page is the one the user starts on, so
        all of its sheets are queued before Results is opened. The page is
        never built with a card that still says "rendering…": the bottom
        progress panel shows the batch on any tab, then Results opens with
        every visible pair complete.
        """
        page = self._sorted_shown_pairs()[:RESULT_PAGE_SIZE]
        if not page:
            return set()
        seen = self._request_page_sheets(page)
        return {
            path
            for path, (file_id, _deadline, _seq, _priority) in self.sheet_loader.pending.items()
            if file_id in seen
        }

    def _request_page_sheets(self: Any, pairs: Sequence[dict[str, Any]]) -> set[int]:
        """Load probes and queue sheets for every file in ``pairs``.

        Byte-identical files share one sheet source, so the request list and
        the returned source IDs hold one entry per exact group.
        """
        self._load_probes_for_pairs(pairs)
        source_ids: list[int] = []
        seen: set[int] = set()
        for fid in self._pair_file_ids(pairs):
            source_id = self._sheet_source_id(fid)
            if source_id in seen:
                continue
            source_row = self.files.get(source_id) or self.files.get(fid)
            if source_row is None:
                continue
            seen.add(source_id)
            source_ids.append(source_id)
            self.sheet_loader.request(source_row, self._duration(source_id), priority=2)
        return set(source_ids)

    def _pair_file_ids(self: Any, comparisons: Sequence[dict[str, Any]]) -> list[int]:
        """Unique file ids in a page, in first-seen order."""
        ids: list[int] = []
        seen: set[int] = set()
        for comparison in comparisons:
            for fid in (comparison["file_a_id"], comparison["file_b_id"]):
                if fid not in seen:
                    seen.add(fid)
                    ids.append(fid)
        return ids

    def _sheet_missing(self: Any, file_row: dict[str, Any]) -> bool:
        """True when a sheet still needs rendering (not cached or failed)."""
        if file_row.get("presence") != "present":
            return False
        source_row = self._sheet_source_row(file_row)
        if self.sheet_loader.cached_sheet(source_row) is not None:
            return False
        path = self.sheet_loader.sheets_dir / sheet_name(source_row)
        attempts, last_fail = self.sheet_loader.failed.get(path, (0, 0.0))
        cooling_down = (
            attempts >= self.sheet_loader._max_attempts
            and time.monotonic() - last_fail < self.sheet_loader._fail_cooldown_s
        )
        return not cooling_down

    def _prefetch_next_page(self: Any, all_pairs: Sequence[dict[str, Any]], rendered: int) -> None:
        """Warm the next page while the current one is being reviewed."""
        if getattr(self, "_rendering_previews", False) or getattr(self, "_scan_active", False):
            # A scan or its first-page preview batch owns the renderer;
            # feeding more background work would only delay it.
            return
        next_pairs = list(all_pairs[rendered : rendered + RESULT_PAGE_SIZE])
        if not next_pairs:
            return
        self._request_page_sheets(next_pairs)

    def _cancel_page_gate(self: Any) -> None:
        """Drop a pending page append; its page is being replaced."""
        self._page_gate_generation += 1
        self._page_gate_ids.clear()
        self._page_gate_callback = None
        self._show_more_button = None

    def _run_page_gate(self: Any, generation: int, callback: Callable[[], None]) -> None:
        if generation == self._page_gate_generation:
            self._reset_status_message()
            callback()

    def _schedule_page_gate(self: Any) -> None:
        callback = self._page_gate_callback
        if callback is None:
            return
        self._page_gate_callback = None
        # Let the sheet signal finish its card updates before the page
        # rebuild runs; rebuilding inside the signal would delete the card
        # whose handler is still on the stack.
        generation = self._page_gate_generation
        QTimer.singleShot(0, lambda: self._run_page_gate(generation, callback))

    def _resolve_page_gate(self: Any, file_id: int) -> None:
        if file_id not in self._page_gate_ids:
            return
        self._page_gate_ids.discard(file_id)
        if not self._page_gate_ids:
            self._schedule_page_gate()

    def _start_page_gate(self: Any, file_ids: Sequence[int], callback: Callable[[], None]) -> None:
        """Hold a page append until every one of its sheets is resolved."""
        self._page_gate_generation += 1
        valid_ids = [
            self._sheet_source_id(fid) for fid in file_ids if self.files.get(fid) is not None
        ]
        valid_ids = list(dict.fromkeys(valid_ids))
        self._page_gate_ids = set(valid_ids)
        self._page_gate_callback = callback
        if self._show_more_button is None:
            self._show_status_message("Preparing previews…", 600_000)
        for fid in valid_ids:
            file_row = self.files.get(fid)
            if file_row is not None:
                self.sheet_loader.request(file_row, self._duration(fid), priority=0)
        if not self._page_gate_ids:
            self._schedule_page_gate()

    def schedule_result_reload(self: Any) -> None:
        """Coalesce repeated restores into one reload — the dialog
        stays instant per click, the Result rebuild happens once.

        The reload is the dismissal-only one: neither call site can have
        changed a file or a comparison, and re-reading those was most of
        the pause between clicks.
        """
        if getattr(self, "_reload_scheduled", False):
            return
        self._reload_scheduled = True
        QTimer.singleShot(300, self._run_scheduled_reload)

    def _run_scheduled_reload(self: Any) -> None:
        self._reload_scheduled = False
        self.reload_dismissals()

    def _on_result_view_changed(self: Any) -> None:
        self._result_sort = self._sort_combo.currentData()
        self._result_hide_decided = self._hide_decided_box.isChecked()
        # A new sort or hide-reviewed view starts at the first page again.
        self._result_render_limit = RESULT_PAGE_SIZE
        self._refresh_result_pairs()

    def _on_result_filter_changed(self: Any) -> None:
        """Read the filter controls, clamp the range, and debounce the redraw."""
        if self._min_match_spin.value() > self._max_match_spin.value():
            self._max_match_spin.setValue(self._min_match_spin.value())
        self._result_path_filter = self._path_filter.text()
        self._result_min_match = self._min_match_spin.value()
        self._result_max_match = self._max_match_spin.value()
        self._result_compact = self._compact_box.isChecked()
        self._result_render_limit = RESULT_PAGE_SIZE
        self._result_filter_timer.start()

    def _on_compact_toggled(self: Any, enabled: bool) -> None:
        """Resize the cards already on screen instead of rebuilding them.

        A rebuild of thousands of cards froze the window when this box was
        ticked. Density is only a per-card height, so the existing cards can
        change in place; their sheets are already loaded and stay loaded.
        """
        self._result_compact = bool(enabled)
        page = self._pair_list_layout.parentWidget() if hasattr(self, "_pair_list_layout") else None
        if page is not None:
            page.setUpdatesEnabled(False)
        try:
            for cards in getattr(self, "cards", {}).values():
                for card in list(cards):
                    try:
                        card.set_compact(enabled)
                    except RuntimeError:
                        # A hidden pair's cards were deleted; drop the stale
                        # wrapper instead of failing the whole toggle.
                        cards.remove(card)
        finally:
            if page is not None:
                page.setUpdatesEnabled(True)

    def _load_probes_for_pairs(self: Any, pairs: Sequence[dict[str, Any]]) -> None:
        """Fetch probe rows for just the pairs about to be rendered."""
        ids = {
            fid
            for comparison in pairs
            for fid in (comparison["file_a_id"], comparison["file_b_id"])
        }
        missing = ids - self.probes.keys()
        if not missing:
            return
        for fid in missing:
            self.probes[fid] = None
        self.probes.update(self.repository.get_probe_metadata_many(missing))

    def _add_show_more(self: Any, layout: QVBoxLayout, total: int, rendered: int) -> None:
        """Say when the page is a first slice and offer the next one."""
        self._show_more_button = None
        if total <= rendered:
            return
        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(2, 4, 2, 0)
        row_layout.setSpacing(8)
        label = QLabel(f"Showing first {rendered:,} of {total:,} matching pairs")
        label.setFont(font_px(11, 400))
        label.setStyleSheet(f"color:{token('text_muted')}")
        row_layout.addWidget(label)
        row_layout.addStretch(1)
        button = QPushButton(f"Show {min(RESULT_PAGE_SIZE, total - rendered):,} more")
        apply_button_role(button, "secondary")
        button.clicked.connect(self._show_more_pairs)
        row_layout.addWidget(button)
        layout.addWidget(row)
        self._show_more_button = button

    def _append_show_more(self: Any, scroll: QScrollArea | None, value: int) -> None:
        self._result_render_limit += RESULT_PAGE_SIZE
        self._refresh_result_pairs()
        if scroll is not None:
            QTimer.singleShot(0, lambda: scroll.verticalScrollBar().setValue(value))

    def _show_more_pairs(self: Any) -> None:
        scroll = getattr(self, "_result_scroll", None)
        value = scroll.verticalScrollBar().value() if scroll is not None else 0
        all_pairs = self._sorted_shown_pairs()
        next_pairs = list(
            all_pairs[self._result_render_limit : self._result_render_limit + RESULT_PAGE_SIZE]
        )
        if not next_pairs:
            return
        self._load_probes_for_pairs(next_pairs)
        missing = [
            fid
            for fid in self._pair_file_ids(next_pairs)
            if self.files.get(fid) is not None and self._sheet_missing(self.files[fid])
        ]
        if missing:
            # The next page is appended only when every sheet it will show
            # is ready; the current page stays usable while that runs, and
            # the new cards never appear with a "rendering…" face.
            if self._show_more_button is not None:
                self._show_more_button.setText("Preparing previews…")
                self._show_more_button.setEnabled(False)
            self._start_page_gate(missing, lambda: self._append_show_more(scroll, value))
            return
        self._append_show_more(scroll, value)

    def _update_review_progress(self: Any) -> None:
        """Say how much of the review is decided, without a section header.

        The Results tab already carries the list's name and count, so the
        page's own heading repeated both and cost a third of a pair's height.
        The filter row now carries the progress instead: a quiet "n of m
        reviewed" and a hairline bar. Reviewed means either half of the pair
        has a decision, the same test Hide reviewed uses, so the number and
        the filter cannot disagree about what "reviewed" means.
        """
        label = getattr(self, "_review_progress_label", None)
        if label is None:
            return
        pairs = self._visible_pairs()
        reviewed = sum(1 for c in pairs if self._pair_decided(c))
        total = len(pairs)
        label.setText(f"{reviewed} of {total} reviewed" if total else "No pairs")
        progress = getattr(self, "_review_progress", None)
        if progress is not None:
            progress.setValue(round(reviewed / total * 100) if total else 0)

    def _update_results_tab_text(self: Any) -> None:
        """Say the shown-pair count on the tab itself.

        The count is what the user came for, so an empty review is obvious
        before the tab is opened. Hiding a pair also updates this: removing
        one pair used to leave the tab reading the pre-hide total until the
        next full reload.
        """
        result_idx = self.tabs.indexOf(self._result_container)
        if result_idx < 0:
            return
        shown = getattr(self, "_result_total_shown", len(self._pair_boxes))
        self.tabs.setTabText(result_idx, f"Results ({shown:,})" if shown else "Results")

    def _renumber_pair_headers(self: Any) -> None:
        """Keep "Pair N of M" true after one pair is hidden in place."""
        total = self._result_total_shown or len(self._pair_headers)
        for index, label in enumerate(self._pair_headers, start=1):
            with contextlib.suppress(RuntimeError):
                label.setText(f"Pair {index} of {total}")

    def _sync_review_controls(self: Any) -> None:
        """Gate the review toolbar on what the page actually holds.

        With no pair at all, Sort by, Hide reviewed, Compare pairs and the
        bulk hide were live controls over an empty list: sorting re-ordered
        nothing and both dialogs opened empty. A filter that hides every pair
        keeps Sort by and Hide reviewed live — they are the way back to the
        pairs the page still holds. Marked files follows its own count: a mark
        can outlive the pair that made it, so its dialog stays reachable while
        the pair list is empty.
        """
        if getattr(self, "_sort_combo", None) is None:
            return
        has_pairs = bool(self.all_pairs)
        has_shown = bool(self._pair_boxes)
        self._sort_combo.setEnabled(has_pairs)
        self._hide_decided_box.setEnabled(has_pairs)
        self._min_match_spin.setEnabled(has_pairs)
        self._max_match_spin.setEnabled(has_pairs)
        self._path_filter.setEnabled(has_pairs)
        self._compact_box.setEnabled(has_pairs)
        self._compare_button.setEnabled(has_shown)
        self._dismiss_all_action.setEnabled(has_shown)
        matching = len(self._shown_pairs())
        self._dismiss_all_action.setText(
            f"Hide all matching… ({_count(matching, 'pair')})"
            if has_shown
            else "Hide all matching…"
        )
        self._quarantine_button.setEnabled(self._marked_count > 0)

    def _evidence_sentence(self: Any, comparison: dict[str, Any]) -> str:
        """The one-line evidence summary shown under a pair header."""
        raw = comparison.get("evidence")
        if not raw:
            return ""
        try:
            evidence = json.loads(raw)
        except (TypeError, ValueError):
            return ""
        parts: list[str] = []
        matched = evidence.get("matching_frames")
        compared = evidence.get("frames_compared")
        if matched is not None and compared is not None:
            parts.append(f"{matched} of {compared} sampled frames matched")
        mode = str(evidence.get("mode") or "")
        if mode == "trim-offset-trim":
            parts.append("trimmed copy")
        elif mode == "trim-offset-speed":
            parts.append("speed-adjusted copy")
        elif mode == "offset-probe":
            parts.append("shift detected")
        coverage = min(
            float(evidence.get("coverage_a", 1.0)),
            float(evidence.get("coverage_b", 1.0)),
        )
        if coverage < 0.95:
            parts.append(f"partial fingerprint ({coverage * 100:.0f}%)")
        audio = evidence.get("audio_distance")
        if audio is not None and float(audio) <= self.config.matching.audio_divergence_threshold:
            parts.append("audio similar")
        return " · ".join(parts)

    def _show_pair_details(self: Any, comparison: dict[str, Any]) -> None:
        details = PairDetailsDialog(self, comparison, self)
        details.exec()
        _release_dialog(details)

    def _open_pair_frame(
        self: Any,
        comparison: dict[str, Any],
        timestamp: float,
        host: QWidget | None = None,
        cover: QWidget | None = None,
    ) -> None:
        """Open the clicked moment at full size for both files in a pair."""
        file_a = self.files.get(comparison["file_a_id"])
        file_b = self.files.get(comparison["file_b_id"])
        if not file_a or not file_b:
            return
        overlay = FrameOverlay(
            host or self,
            Path(file_a["original_path"]),
            Path(file_b["original_path"]),
            timestamp,
            self.config.matching.ffmpeg_path,
            cover=cover,
        )
        overlay.show()
        overlay.raise_()

    def _add_pair_boxes(self: Any, layout: QVBoxLayout, pairs: list[dict[str, Any]]) -> None:
        floor = self.config.matching.possible_threshold
        for index, c in enumerate(pairs, start=1):
            fa, fb = self.files.get(c["file_a_id"]), self.files.get(c["file_b_id"])
            if not fa or not fb:
                continue
            box = PairBox(c)
            box_layout = QVBoxLayout(box)
            box_layout.setContentsMargins(0, 0, 0, 0)
            box_layout.setSpacing(0)
            header = QWidget()
            header.setObjectName("pairHeader")
            header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            header.setStyleSheet(
                f"QWidget#pairHeader{{background:transparent;"
                f"border-bottom:1px solid {token('divider')};}}"
            )
            header_layout = QVBoxLayout(header)
            header_layout.setContentsMargins(12, 7, 8, 7)
            header_layout.setSpacing(6)
            info_widget = QWidget()
            info_row = QHBoxLayout(info_widget)
            info_row.setContentsMargins(0, 0, 0, 0)
            info_row.setSpacing(8)
            actions_widget = QWidget()
            actions_row = FlowLayout(actions_widget, spacing=8)
            pair_label = QLabel(f"Pair {index} of {self._result_total_shown}")
            pair_label.setFont(tabular_font(font_px(11, 400)))
            pair_label.setStyleSheet(f"color:{token('text_faint')}")
            info_row.addWidget(pair_label)
            self._pair_headers.append(pair_label)
            box.header_label = pair_label
            class_label = _CLASS_LABELS.get(
                str(c.get("classification") or ""),
                str(c.get("classification") or "Match"),
            )
            fraction = float(c.get("match_fraction") or 0.0)
            confidence = _match_color(fraction, floor)
            dot_halo = QLabel()
            dot_halo.setObjectName("confidenceDotHalo")
            dot_halo.setFixedSize(13, 13)
            dot_halo.setStyleSheet(
                "border-radius:6px;background:" + _with_alpha(confidence, 0.13) + ";"
            )
            dot = QLabel(dot_halo)
            dot.setObjectName("confidenceDot")
            dot.setFixedSize(7, 7)
            dot.move(3, 3)
            dot.setStyleSheet("border-radius:3px;background:" + confidence + ";")
            info_row.addWidget(dot_halo)
            class_text = QLabel(class_label)
            class_text.setFont(font_px(12, 600))
            class_text.setStyleSheet(f"color:{token('text_secondary')}")
            info_row.addWidget(class_text)
            percentage = QLabel(f"{fraction * 100:.2f}% frame match")
            percentage.setObjectName("confidencePill")
            percentage.setFont(tabular_font(font_px(10, 600)))
            percentage.setStyleSheet(
                "QLabel{"
                f"background:{_with_alpha(confidence, 0.14)};"
                f"color:{confidence};"
                f"border:1px solid {_with_alpha(confidence, 0.30)};"
                "border-radius:9px;padding:2px 7px;}"
            )
            # The pair bar's 30 px buttons set the row height; left to the
            # layout the label stretched to that height and the 20 px pill
            # looked like a lozenge.  Size it to its own content and centre it.
            percentage.setFixedHeight(20)
            info_row.addWidget(percentage, 0, Qt.AlignmentFlag.AlignVCenter)
            evidence_text = self._evidence_sentence(c)
            if evidence_text:
                evidence = ElidedLabel(evidence_text)
                evidence.setFont(font_px(11, 400))
                evidence.setStyleSheet(f"color:{token('text_muted')};")
                evidence.setMinimumWidth(120)
                info_row.addWidget(evidence, 1)
            else:
                info_row.addStretch(1)
            details = QPushButton("Details")
            details.setToolTip("Show the raw evidence and exact metrics for this pair")
            details.clicked.connect(lambda _c=False, comp=c: self._show_pair_details(comp))
            apply_button_role(details, "ghost")
            info_row.addWidget(details)
            # One scope label, two one-click reasons: the reviewer usually
            # knows which of the two outcomes applies before reaching for the
            # mouse, so neither reason hides inside a menu.
            hide_scope = QLabel("Hide from all scans:")
            hide_scope.setFont(font_px(11, 400))
            hide_scope.setStyleSheet(f"color:{token('text_muted')}")
            actions_row.addWidget(hide_scope, 0, Qt.AlignmentFlag.AlignVCenter)
            keep_duplicates = QPushButton("Keep duplicates")
            keep_duplicates.setToolTip(
                "These are duplicates; keep both copies. Hide this pair from "
                "this and every future scan — Undo for a few seconds, or "
                "bring it back from Hidden matches."
            )
            keep_duplicates.clicked.connect(
                lambda _c=False, comp=c, b=box: self._dismiss_pair(
                    comp, b, reason=DISMISS_REASON_KEEP_DUPLICATES
                )
            )
            apply_button_role(keep_duplicates, "secondary")
            actions_row.addWidget(keep_duplicates, 0)
            false_positive = QPushButton("False positive")
            false_positive.setToolTip(
                "These are not duplicates. Hide this pair from this and every "
                "future scan — Undo for a few seconds, or bring it back from "
                "Hidden matches."
            )
            false_positive.clicked.connect(
                lambda _c=False, comp=c, b=box: self._dismiss_pair(
                    comp, b, reason=DISMISS_REASON_FALSE_POSITIVE
                )
            )
            apply_button_role(false_positive, "secondary")
            actions_row.addWidget(false_positive, 0)
            top = TwoRowBar(info_widget, actions_widget, spacing=8)
            top.set_compact(self._review_compact)
            self._pair_header_bars.append(top)
            header_layout.addWidget(top)
            box_layout.addWidget(header)
            grid = CardGrid()
            peers = [(fa, self.probes.get(fa["id"])), (fb, self.probes.get(fb["id"]))]
            keeper_id, reasons, tie_label = self._pair_keeper(peers, c.get("classification"))
            for f, probe in peers:
                card = FileCard(
                    self,
                    f,
                    probe,
                    peers,
                    keeper_id is not None and f["id"] != keeper_id,
                    reasons.get(f["id"], []),
                    tie_label,
                    compact=getattr(self, "_result_compact", False),
                )
                card.frame_requested.connect(
                    lambda timestamp, comparison=c: self._open_pair_frame(comparison, timestamp)
                )
                self.cards.setdefault(f["id"], []).append(card)
                grid.add_card(card)
            grid_row = QHBoxLayout()
            grid_row.setContentsMargins(10, 10, 10, 10)
            grid_row.addWidget(grid)
            box_layout.addLayout(grid_row)
            layout.addWidget(box)
            self._pair_boxes.append(box)

    def _dismiss_pair(
        self: Any,
        comparison: dict[str, Any],
        box: PairBox,
        *,
        reason: str,
    ) -> None:
        """Hide a pair from this and every future scan for a named reason.

        The write goes in at once and the row leaves the page; the toast is
        the short way back. It is not a deferred write: the row's content pair
        is read before the dismissal so Undo can withdraw the *content* half
        as well as the path row, the same call the Hidden-matches dialog uses.
        """
        self._last_hide = self._write_dismissal(comparison, reason)
        self.all_pairs.remove(comparison)
        # The hidden pair's cards are about to be destroyed; drop them from
        # the per-file registry so sheet/decision updates and compact toggles
        # do not touch deleted wrappers.
        for card in box.findChildren(FileCard):
            raw_fid = card.file_row.get("id")
            if raw_fid is None:
                continue
            card_fid = int(raw_fid)
            card_list = self.cards.get(card_fid)
            if card_list and card in card_list:
                card_list.remove(card)
                if not card_list:
                    self.cards.pop(card_fid, None)
        self._pair_boxes.remove(box)
        with contextlib.suppress(ValueError, AttributeError):
            self._pair_headers.remove(box.header_label)
        box.hide()
        _release_dialog(box)
        # The hidden pair is not hidden by a filter, it is gone. Counting it
        # as hidden made the section say "1 hidden" for a list nobody was
        # filtering, and the tab kept the old total
        self._pairs_hidden = len(self.all_pairs) - len(self._shown_pairs())
        self._result_total_shown = len(self._shown_pairs())
        self._update_review_progress()
        self._update_results_tab_text()
        self._renumber_pair_headers()
        # The pair is gone from the page, so the toolbar figure has to follow
        # it now — a full rebuild would refresh it, but only much later
        self._refresh_savings()
        self._sync_review_controls()
        if not self._pair_boxes:
            # The page has no rebuild in flight when the final row leaves.
            # Insert the "all hidden" state into the layout it was built
            # with, so the reviewer is not left looking at an empty page
            # while the toast is the only thing on screen.
            list_layout = getattr(self, "_pair_list_layout", None)
            if list_layout is not None:
                list_layout.insertWidget(0, self._empty_result_hint())
        toast = getattr(self, "_review_toast", None)
        if toast is not None:
            toast.show_message(f"Match hidden · {_dismiss_reason_text(reason)}")

    def _undo_last_hide(self: Any) -> None:
        """Bring back the pair the toast just hid.

        Deletes the dismissal rows before withdrawing them in memory — the
        content-pair check asks what is still stored. The review rebuild this
        causes is the same cheap in-place path the Hidden-pairs dialog uses,
        so the row returns in full rather than as a re-shown dead widget.
        """
        pending = getattr(self, "_last_hide", None)
        if pending is None:
            return
        key_a, key_b, content = pending
        self._last_hide = None
        toast = getattr(self, "_review_toast", None)
        if toast is not None:
            toast.hide_toast()
        self.repository.undismiss_pair(key_a, key_b)
        self.repository.commit()
        self.withdraw_dismissal(key_a, key_b, content)

    def _dismiss_all_shown(self: Any) -> None:
        """Hide every pair currently visible in the Result view for one reason.

        Exists for classes of false positive that no signal separates — e.g.
        silent same-parameter generated clips. Clearing them one pair at a
        time is the only other option; this respects the active sort and
        "Hide reviewed".
        """
        pairs = self._shown_pairs()
        if not pairs:
            return
        box = QMessageBox(self)
        box.setWindowTitle("Hide all shown")
        box.setText(f"Hide {_count(len(pairs), 'pair')} from this and every future scan?")
        box.setInformativeText(
            "Choose why they are hidden. Both choices keep the files and can "
            "be undone from Hidden matches."
        )
        keep_duplicates = box.addButton("Keep duplicates", QMessageBox.ButtonRole.AcceptRole)
        false_positive = box.addButton("False positive", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        clicked = box.clickedButton()
        if clicked is keep_duplicates:
            reason = DISMISS_REASON_KEEP_DUPLICATES
        elif clicked is false_positive:
            reason = DISMISS_REASON_FALSE_POSITIVE
        else:
            _release_dialog(box)
            return
        _release_dialog(box)
        keys = [
            (
                self.files[c["file_a_id"]]["normalized_path_key"],
                self.files[c["file_b_id"]]["normalized_path_key"],
            )
            for c in pairs
            if c["file_a_id"] in self.files and c["file_b_id"] in self.files
        ]
        written = self.repository.dismiss_pairs(keys, reason=reason)
        self.repository.commit()
        logger.info(f"hidden {written} pair(s) from the Result view as {reason}")
        self.schedule_result_reload()

    def _on_sheet_ready(self: Any, file_id: int, sheet_path: str) -> None:
        if self._closing:
            return
        # Update every visible instance — a file may appear in multiple
        # pairs/groups, and exact copies share one rendered sheet; resolving
        # only the last-built card left the rest stuck on 'rendering…'
        for alias_id in self._sheet_alias_ids(file_id):
            for card in self.cards.get(alias_id, ()):
                # Stale card refs (deleted C++ objects) must not abort the loop
                with contextlib.suppress(RuntimeError):
                    card.set_sheet(sheet_path)
            self._resolve_page_gate(alias_id)

    def _on_sheet_failed(self: Any, file_id: int) -> None:
        if self._closing:
            return
        for alias_id in self._sheet_alias_ids(file_id):
            for card in self.cards.get(alias_id, ()):
                with contextlib.suppress(RuntimeError):
                    card.set_sheet_failed()
            self._resolve_page_gate(alias_id)
