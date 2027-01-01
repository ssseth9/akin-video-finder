"""Secondary GUI dialogs: pair details, actions, hidden pairs, and settings."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import Callable
from datetime import datetime
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEvent, QObject, Qt, QThread, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from akin_video_finder.application.actions import ActionService
from akin_video_finder.gui.delegates import ActionLinkDelegate, TwoLineDelegate
from akin_video_finder.gui.formatting import (
    _CLASS_LABELS,
    _count,
    _dismiss_reason_text,
    _format_codec,
    _format_fps,
    _format_size,
    _size_text,
)
from akin_video_finder.gui.theme import apply_button_role, font_px, token
from akin_video_finder.gui.ui_utils import (
    _clear_layout,
    _completion_message,
    _destructive_confirm,
    _picker_start_directory,
)
from akin_video_finder.gui.widgets import CountChip, EmptyState, KeyedButton
from akin_video_finder.persistence.repository import (
    DISMISS_REASON_FALSE_POSITIVE,
    DISMISS_REASON_KEEP_DUPLICATES,
    DatabaseRepository,
)

if TYPE_CHECKING:
    from akin_video_finder.gui.main_window import MainWindow

logger = logging.getLogger(__name__)

_HIDDEN_MATCHES_BODY = (
    "Hidden matches stay out of this scan and future scans. "
    "Bring one back from the Hidden matches list."
)


class PairDetailsDialog(QDialog):
    """The raw evidence behind a pair, kept out of the review surface.

    The pair header and the Compare evidence strip say the sentence a reviewer
    needs; the distance, mode, coverage and exact metrics live here so the
    surface does not turn into a diagnostic dump.
    """

    def __init__(
        self,
        window: MainWindow,
        comparison: dict[str, Any],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Pair details")
        self.setMinimumWidth(680)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)
        title = QLabel("Pair details")
        title.setFont(font_px(15, 600))
        title.setStyleSheet(f"color:{token('text')}")
        layout.addWidget(title)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(6)

        def row(label: str, value: str) -> None:
            key = QLabel(label)
            key.setFont(font_px(11, 400))
            key.setStyleSheet(f"color:{token('text_muted')}")
            val = QLabel(value or "—")
            val.setFont(font_px(12, 400))
            val.setStyleSheet(f"color:{token('text')}")
            val.setWordWrap(True)
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addRow(key, val)

        row("Mean frame distance", f"{float(comparison.get('mean_frame_distance') or 0.0):.4f}")
        row(
            "Frame match",
            f"{float(comparison.get('match_fraction') or 0.0) * 100:.1f} %",
        )
        comparison_class = str(comparison.get("classification") or "")
        row(
            "Classification",
            # The raw enum leaked into the only human-facing row in the
            # dialog; the wording is the same one the pair header uses
            _CLASS_LABELS.get(comparison_class, comparison_class or "—"),
        )
        evidence: dict[str, Any] = {}
        if comparison.get("evidence"):
            try:
                evidence = json.loads(comparison["evidence"])
            except (TypeError, ValueError):
                evidence = {}
        if evidence:
            row("Mode", str(evidence.get("mode") or "—"))
            row(
                "Frames matched",
                f"{evidence.get('matching_frames', '—')} of {evidence.get('frames_compared', '—')}",
            )
            divergent = evidence.get("local_divergent_blocks")
            row(
                "Local detail divergence",
                f"{float(divergent) * 100:.1f} %" if divergent is not None else "—",
            )
            coverage_a = float(evidence.get("coverage_a", 1.0))
            coverage_b = float(evidence.get("coverage_b", 1.0))
            row(
                "Fingerprint coverage",
                f"A {coverage_a * 100:.1f} % · B {coverage_b * 100:.1f} %",
            )
            offset = evidence.get("offset_seconds")
            row("Offset", f"{float(offset):+.3f} s" if offset is not None else "—")
            audio = evidence.get("audio_distance")
            row("Audio distance", f"{float(audio):.4f}" if audio is not None else "—")
        for label, fid in (
            ("File A", comparison.get("file_a_id")),
            ("File B", comparison.get("file_b_id")),
        ):
            file_row = window.files.get(fid) if fid is not None else None
            probe = window.probes.get(fid) if fid is not None else None
            if not file_row:
                row(label, "—")
                continue
            row(label, str(file_row.get("original_path") or "—"))
            size_bytes = int(file_row.get("size") or 0)
            duration_s = float(probe["container_duration"] or 0.0) if probe else 0.0
            width = int(probe["primary_video_width"] or 0) if probe else 0
            height = int(probe["primary_video_height"] or 0) if probe else 0
            bitrate = float(probe["container_bitrate"] or 0.0) if probe else 0.0
            row(
                f"{label} metrics",
                " · ".join(
                    (
                        f"{size_bytes:,} bytes",
                        f"{duration_s:.2f} s" if duration_s else "?",
                        f"{width} × {height}" if width and height else "?",
                        _format_fps(probe["primary_video_fps"] if probe else None),
                        f"{bitrate:,.0f} bps" if bitrate else "?",
                        _format_codec(str(probe["primary_video_codec"] or "")) if probe else "?",
                    )
                ),
            )
        layout.addLayout(form)
        layout.addStretch(1)
        close = QPushButton("Close")
        apply_button_role(close, "secondary")
        close.clicked.connect(self.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)


def _thin_scrollbar_style() -> str:
    """QSS for a slim vertical scrollbar that sits on the widget's edge."""
    return (
        "QScrollBar:vertical{width:8px;background:transparent;margin:0;}"
        f"QScrollBar::handle:vertical{{background:{token('border')};"
        "border-radius:4px;min-height:30px;}"
        "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{"
        "height:0;border:none;}"
        "QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical{"
        "background:transparent;}"
    )


class AppearanceDialog(QDialog):
    """Theme and contrast switch without closing the app."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.setWindowTitle("Appearance")
        self.resize(460, 300)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 12)
        layout.setSpacing(10)
        intro = QLabel(
            "Theme, contrast, and reduced motion apply immediately. Interface "
            "scale takes effect the next time Akin starts."
        )
        intro.setWordWrap(True)
        intro.setFont(font_px(11, 400))
        intro.setStyleSheet(f"color:{token('text_muted')}")
        layout.addWidget(intro)
        form = QFormLayout()
        form.setSpacing(8)
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("Follow system", "system")
        self.theme_combo.addItem("Light", "light")
        self.theme_combo.addItem("Dark", "dark")
        current = window.config.appearance.theme
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(current)))
        form.addRow("Theme", self.theme_combo)
        self.scale_spin = QSpinBox()
        self.scale_spin.setRange(75, 200)
        self.scale_spin.setSuffix("%")
        self.scale_spin.setValue(round(window.config.appearance.scale * 100))
        self.scale_spin.setToolTip("Affects text and controls across the whole window")
        form.addRow("Interface scale", self.scale_spin)
        layout.addLayout(form)
        self.reduce_motion_box = QCheckBox("Reduce motion")
        self.reduce_motion_box.setChecked(window.config.appearance.reduce_motion)
        self.reduce_motion_box.setToolTip(
            "Snap the progress bar to real updates instead of easing and "
            "creeping, and turn off menu, combo, and tooltip fades."
        )
        layout.addWidget(self.reduce_motion_box)
        self.high_contrast_box = QCheckBox("High contrast")
        self.high_contrast_box.setChecked(window.config.appearance.high_contrast)
        layout.addWidget(self.high_contrast_box)
        layout.addStretch(1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        apply_button_role(cancel, "secondary")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        save = QPushButton("Apply")
        save.clicked.connect(self.accept)
        apply_button_role(save, "primary")
        buttons.addWidget(save)
        layout.addLayout(buttons)

    @property
    def values(self) -> dict[str, Any]:
        return {
            "theme": self.theme_combo.currentData(),
            "scale": self.scale_spin.value() / 100.0,
            "reduce_motion": self.reduce_motion_box.isChecked(),
            "high_contrast": self.high_contrast_box.isChecked(),
        }


class ProtectedFoldersDialog(QDialog):
    """Manage folders that may be scanned but never moved or deleted."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.main_window = window
        self.paths = list(window.config.actions.protected_paths)
        self.setWindowTitle("Protected folders")
        self.resize(680, 460)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 12)
        outer.setSpacing(10)
        title = QLabel("Protected folders")
        title.setFont(font_px(20, 600))
        title.setStyleSheet(f"color:{token('text')}")
        outer.addWidget(title)
        intro = QLabel(
            "Files under these folders can be scanned and reviewed, but actions "
            "will never move or delete them. A whole drive is protected by "
            "listing its root."
        )
        intro.setWordWrap(True)
        intro.setFont(font_px(11, 400))
        intro.setStyleSheet(f"color:{token('text_muted')}")
        outer.addWidget(intro)
        self.list_widget = QListWidget()
        self.list_widget.setAccessibleName("Protected folders")
        self.list_widget.currentRowChanged.connect(lambda _row: self._update_remove_enabled())
        self._empty_state = EmptyState(
            "shield",
            "No protected folders yet",
            "Add a folder to protect it from actions.",
            parent=self,
        )
        self._empty_state.hide()
        outer.addWidget(self._empty_state, 1)
        outer.addWidget(self.list_widget, 1)
        edit_row = QHBoxLayout()
        edit_row.setSpacing(8)
        add = QPushButton("Add folder…")
        apply_button_role(add, "secondary")
        add.clicked.connect(self._add_folder)
        edit_row.addWidget(add)
        self._remove_button = QPushButton("Remove selected")
        apply_button_role(self._remove_button, "secondary")
        self._remove_button.clicked.connect(self._remove_selected)
        edit_row.addWidget(self._remove_button)
        edit_row.addStretch(1)
        outer.addLayout(edit_row)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)
        cancel = QPushButton("Cancel")
        apply_button_role(cancel, "secondary")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        save = QPushButton("Save")
        apply_button_role(save, "primary")
        save.clicked.connect(self.accept)
        actions.addWidget(save)
        outer.addLayout(actions)
        self._reload()

    def _reload(self) -> None:
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        self.list_widget.addItems(self.paths)
        self.list_widget.blockSignals(False)
        has_paths = bool(self.paths)
        self.list_widget.setVisible(has_paths)
        self._empty_state.setVisible(not has_paths)
        self._update_remove_enabled()

    def _update_remove_enabled(self) -> None:
        self._remove_button.setEnabled(self.list_widget.currentRow() >= 0)

    def _add_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self,
            "Choose folder to protect",
            _picker_start_directory(self.main_window._last_picker_dir),
        )
        if not path:
            return
        self.main_window._last_picker_dir = path
        key = os.path.normcase(str(Path(path).resolve(strict=False)))
        existing = {os.path.normcase(str(Path(item).resolve(strict=False))) for item in self.paths}
        if key not in existing:
            self.paths.append(path)
            self._reload()

    def _remove_selected(self) -> None:
        row = self.list_widget.currentRow()
        if row >= 0:
            self.paths.pop(row)
            self._reload()
            self.list_widget.setCurrentRow(min(row, len(self.paths) - 1))


class _ActionWorker(QThread):
    """Run a file action off the GUI thread with its own DB connection."""

    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, work: Callable[[], Any], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._work = work

    def run(self) -> None:
        try:
            result = self._work()
        except Exception as exc:
            logger.exception("Background file action failed")
            self.failed.emit(str(exc))
            return
        self.succeeded.emit(result)


class ActionsDialog(QDialog):
    """Review marked files: move them to a chosen folder, or delete
    (Recycle Bin first); also manages prior quarantined/moved items."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.main_window = window
        self.service = ActionService(window.repository, window.config.actions.protected_paths)
        self._last_move_dir: str | None = None
        self._action_worker: _ActionWorker | None = None
        self.setWindowTitle("Actions for marked files")
        self.resize(1100, 640)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        header_row = QHBoxLayout()
        header_row.setContentsMargins(16, 14, 16, 6)
        header_row.setSpacing(8)
        self._title_label = QLabel()
        self._title_label.setFont(font_px(20, 600))
        self._title_label.setStyleSheet(f"color:{token('text')}")
        self._title_label.setTextFormat(Qt.TextFormat.RichText)
        header_row.addWidget(self._title_label)
        header_row.addStretch(1)
        outer.addLayout(header_row)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(_thin_scrollbar_style())
        container = QWidget()
        # The file list is the dialog's content: it gets the whole body width
        # and the whole spare height, so its own scrollbar sits on the right
        # edge instead of behind a strip of page. Rows that are not the list
        # (warnings, skipped files, prior actions) carry their own right inset.
        self.content_layout = QVBoxLayout(container)
        self.content_layout.setContentsMargins(16, 0, 0, 12)
        self.content_layout.setSpacing(8)
        scroll.setWidget(container)
        outer.addWidget(scroll, 1)
        self.buttons_layout = QHBoxLayout()
        self.buttons_layout.setContentsMargins(16, 4, 16, 12)
        self.buttons_layout.setSpacing(12)
        outer.addLayout(self.buttons_layout)
        self._rebuild()

    def _rebuild(self) -> None:
        _clear_layout(self.content_layout)

        plan = self.service.plan_removals(self.main_window.scan_id)
        pending = self.service.pending_quarantine()
        actions = self.service.pending_actions()
        lost_sets = self.main_window.fully_removed_sets({str(r.path) for r in plan.removals})

        if plan.removals:
            self._title_label.setText(
                f"{_count(len(plan.removals), 'file')} totaling "
                f"<span style='color:{token('success_text')}'>"
                f"{_format_size(plan.total_bytes)}</span> marked for removal"
            )
        else:
            self._title_label.setText("Actions for marked files")

        if not plan.removals and not plan.skipped and not pending and not actions:
            empty = EmptyState(
                "shield",
                "Nothing marked for removal",
                "Mark copies in Results, then come back here to move or delete them.",
            )
            empty.add_action("Back to Results", "primary", self._back_to_results)
            self._add_indented(empty)
            self.content_layout.addStretch(1)
            self._build_footer(plan, pending)
            return

        if plan.removals:
            if lost_sets:
                # Only decisions written before the pair invariant was
                # enforced can reach this state; the review can no longer
                # select both copies of a pair by itself
                names = [
                    (self.main_window.files.get(fid) or {}).get("name", f"file {fid}")
                    for group in lost_sets
                    for fid in sorted(group)
                ]
                warning = QLabel(
                    f"This removes every copy of {_count(len(lost_sets), 'video')} — "
                    "nothing would be left."
                )
                warning.setWordWrap(True)
                warning.setFont(font_px(12, 600))
                warning.setStyleSheet(
                    f"color:{token('danger')};background:{token('danger_soft')};"
                    f"border:1px solid {token('danger')};border-radius:6px;"
                    "padding:8px 10px;"
                )
                warning.setToolTip("\n".join(names))
                self._add_indented(warning)

            table = QTableWidget(len(plan.removals) + 1, 2)
            table.setHorizontalHeaderLabels(["File", "Size"])
            file_header = table.horizontalHeaderItem(0)
            if file_header is not None:
                file_header.setTextAlignment(
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                )
            size_header = table.horizontalHeaderItem(1)
            if size_header is not None:
                size_header.setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
            table.verticalHeader().setVisible(False)
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
            table.setShowGrid(False)
            table.setWordWrap(False)
            table.setItemDelegateForColumn(0, TwoLineDelegate())
            table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            table.setStyleSheet(
                "QTableWidget{background:transparent;border:none;}"
                f"QHeaderView::section{{background:transparent;color:{token('text_muted')};"
                "border:none;border-bottom:1px solid "
                f"{token('divider')};padding:4px 6px;font-weight:600;}}" + _thin_scrollbar_style()
            )
            header_view = table.horizontalHeader()
            header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
            gap_row = 16
            table.verticalHeader().setMinimumSectionSize(gap_row)
            table.setRowHeight(0, gap_row)
            widest_size = max(
                (
                    table.fontMetrics().horizontalAdvance(_format_size(r.size))
                    for r in plan.removals
                ),
                default=0,
            )
            size_column_width = (
                max(
                    widest_size,
                    header_view.sectionSizeHint(1),
                    table.fontMetrics().horizontalAdvance("999.99 GB"),
                )
                + 28
            )
            table.setColumnWidth(1, size_column_width)
            for row, removal in enumerate(plan.removals, start=1):
                path = Path(removal.path)
                cell = QTableWidgetItem(path.name)
                cell.setData(Qt.ItemDataRole.UserRole + 1, path.name)
                cell.setData(Qt.ItemDataRole.UserRole + 2, str(path.parent))
                cell.setToolTip(str(removal.path))
                table.setItem(row, 0, cell)
                size_item = QTableWidgetItem(_format_size(removal.size))
                size_item.setTextAlignment(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
                size_item.setForeground(QColor(token("text_secondary")))
                table.setItem(row, 1, size_item)
                table.setRowHeight(row, 40)
            # The list owns the dialog's spare height: no fitted cap, so a
            # tall window shows more rows and a long list scrolls in place,
            # with its scrollbar on the dialog's right edge.
            table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            table_row = QHBoxLayout()
            table_row.setContentsMargins(0, 0, 0, 0)
            table_row.addWidget(table)
            self.content_layout.addLayout(table_row, 1)
        else:
            empty = EmptyState(
                "shield",
                "Nothing marked for removal",
                "Mark copies in Results, then come back here to move or delete them.",
            )
            empty.add_action("Back to Results", "primary", self._back_to_results)
            self.content_layout.addStretch(1)
            self._add_indented(empty)
            self.content_layout.addStretch(1)

        if plan.skipped:
            box = QGroupBox(f"{_count(len(plan.skipped), 'file')} skipped by the safety check")
            skip_layout = QVBoxLayout(box)
            bad = token("danger")
            for s in plan.skipped:
                lbl = QLabel(f"<span style='color:{bad}'>{s.reason}</span> — {s.path}")
                lbl.setWordWrap(True)
                skip_layout.addWidget(lbl)
            self._add_indented(box)

        if actions:
            box = QGroupBox("Moved / quarantined")
            actions_layout = QVBoxLayout(box)
            for a in actions:
                action_row = QHBoxLayout()
                status_color = {
                    "executed": token("success"),
                    "restored": token("text_muted"),
                    "deleted": token("text_muted"),
                    "failed": token("danger"),
                }.get(a["status"], token("text_muted"))
                destination = (
                    a["source_path"]
                    if a["status"] == "restored"
                    else (a.get("quarantine_path") or a["source_path"])
                )
                label = QLabel(
                    f"<span style='color:{status_color}'>{escape(str(a['status']))}</span> "
                    f"{escape(Path(a['source_path']).name)}"
                    f"<br><span style='color:{token('text_muted')}'>"
                    f"{escape(str(destination))}</span>"
                )
                label.setWordWrap(True)
                label.setToolTip(f"{a['source_path']} → {a['quarantine_path']}")
                action_row.addWidget(label, 1)
                quarantine_exists = bool(
                    a.get("quarantine_path") and Path(a["quarantine_path"]).exists()
                )
                if a["status"] in {"executed", "pending", "failed"} and quarantine_exists:
                    restore = QPushButton("Restore")
                    apply_button_role(restore, "secondary")
                    restore.clicked.connect(lambda _c=False, aid=a["id"]: self._restore(aid))
                    action_row.addWidget(restore)
                actions_layout.addLayout(action_row)
            self._add_indented(box)

        pending_sizes: list[int] = []
        for a in pending:
            try:
                pending_sizes.append(Path(a["quarantine_path"]).stat().st_size)
            except OSError:
                continue
        if pending and pending_sizes:
            pending_size = sum(pending_sizes)
            empty_quarantine = QPushButton(
                f"Delete quarantined files permanently — "
                f"{_count(len(pending_sizes), 'file')} ({_size_text(pending_size)})"
            )
            apply_button_role(empty_quarantine, "danger_ghost")
            empty_quarantine.clicked.connect(
                lambda: self._empty_quarantine(len(pending), pending_size)
            )
            self._add_indented(empty_quarantine)

        # The table's stretch owns the spare height; a stretch after it
        # would split that height and leave the list short again.
        if not plan.removals:
            self.content_layout.addStretch(1)
        self._build_footer(plan, pending)

    def _add_indented(self, widget: QWidget) -> None:
        """Add a body row with the page's right inset; the file list keeps none."""
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 16, 0)
        row.addWidget(widget)
        self.content_layout.addLayout(row)

    def _build_footer(self, plan: Any, pending: list[dict[str, Any]]) -> None:
        _clear_layout(self.buttons_layout)
        self.close_button = KeyedButton("Close", "Esc", "right", "secondary", label_weight=400)
        self.close_button.setToolTip("Close (Esc)")
        self.close_button.setAccessibleName("Close actions")
        self.close_button.clicked.connect(self.accept)
        self.buttons_layout.addWidget(self.close_button)
        self.buttons_layout.addStretch(1)
        if plan.removals:
            move = QPushButton(f"Move {_count(len(plan.removals), 'file')}…")
            apply_button_role(move, "secondary")
            move.setDefault(True)
            move.clicked.connect(lambda: self._move(plan))
            self.buttons_layout.addWidget(move)
            move.setFocus()
            delete = QPushButton(f"Delete {_count(len(plan.removals), 'file')}…")
            apply_button_role(delete, "danger")
            delete.clicked.connect(lambda: self._delete(plan))
            self.buttons_layout.addWidget(delete)

    def _back_to_results(self) -> None:
        self.accept()
        self.main_window.tabs.setCurrentWidget(self.main_window._result_container)

    def closeEvent(self, event: Any) -> None:
        if self._action_worker is not None and self._action_worker.isRunning():
            event.ignore()
            return
        super().closeEvent(event)

    def _run_action(
        self,
        label: str,
        work: Callable[[], Any],
        on_success: Callable[[Any], None],
        progress: str,
    ) -> None:
        if self._action_worker is not None and self._action_worker.isRunning():
            return
        self.setEnabled(False)
        self.setWindowTitle(f"{label} — {progress}…")
        worker = _ActionWorker(work, self)
        self._action_worker = worker

        def finish() -> None:
            self._action_worker = None
            self.setEnabled(True)
            self.setWindowTitle("Actions for marked files")

        def succeeded(result: Any) -> None:
            finish()
            on_success(result)

        def failed(message: str) -> None:
            finish()
            QMessageBox.warning(self, f"{label} failed", message)

        worker.succeeded.connect(succeeded)
        worker.failed.connect(failed)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _move(self, plan: Any) -> None:
        dest = QFileDialog.getExistingDirectory(
            self,
            "Move marked files to…",
            _picker_start_directory(self._last_move_dir or self.main_window._last_picker_dir),
        )
        if not dest:
            return
        self._last_move_dir = dest
        self.main_window._last_picker_dir = dest
        scan_id = self.main_window.scan_id
        protected = self.main_window.config.actions.protected_paths
        db_path = self.main_window.repository.db_path

        def work() -> dict[str, Any]:
            repository = DatabaseRepository(db_path)
            try:
                service = ActionService(repository, protected)
                return service.move_files(plan, Path(dest), scan_id)
            finally:
                repository.close()

        def done(result: dict[str, Any]) -> None:
            names = [Path(removal.path).name for removal in plan.removals]
            _completion_message(
                self,
                "Move complete",
                f"Moved {result['moved']} of {_count(len(plan.removals), 'file')}",
                f"Destination: {dest}\nFailed: {result['failed']}\nSkipped: {result['skipped']}",
                "Moved files:\n" + "\n".join(names) if names else "",
            )
            self.main_window.reload_data()
            self._rebuild()

        self._run_action("Move", work, done, "moving files")

    def _delete(self, plan: Any) -> None:
        lost_sets = self.main_window.fully_removed_sets({str(r.path) for r in plan.removals})
        lost = (
            f"\n\nThis includes every copy of {_count(len(lost_sets), 'video')};"
            " nothing would be left."
            if lost_sets
            else ""
        )
        if not _destructive_confirm(
            self,
            "Delete marked files",
            f"Delete {_count(len(plan.removals), 'file')} ({_size_text(plan.total_bytes)})?{lost}",
            "Delete",
            "They go to the Recycle Bin where possible; files the bin "
            "refuses move to quarantine and stay restorable.",
        ):
            return
        scan_id = self.main_window.scan_id
        protected = self.main_window.config.actions.protected_paths
        db_path = self.main_window.repository.db_path

        def work() -> dict[str, Any]:
            repository = DatabaseRepository(db_path)
            try:
                service = ActionService(repository, protected)
                return service.delete_files(plan, scan_id)
            finally:
                repository.close()

        def done(result: dict[str, Any]) -> None:
            _completion_message(
                self,
                "Delete complete",
                f"Deleted {result['trashed'] + result['quarantined']} of "
                f"{_count(len(plan.removals), 'file')}",
                f"Recycled: {result['trashed']}\nMoved to quarantine: "
                f"{result['quarantined']}\nFailed: {result['failed']}\n"
                f"Skipped: {result['skipped']}",
                "Files:\n" + "\n".join(Path(r.path).name for r in plan.removals),
            )
            self.main_window.reload_data()
            self._rebuild()

        self._run_action("Delete", work, done, "deleting files")

    def _restore(self, action_id: int) -> None:
        protected = self.main_window.config.actions.protected_paths
        db_path = self.main_window.repository.db_path

        def work() -> bool:
            repository = DatabaseRepository(db_path)
            try:
                service = ActionService(repository, protected)
                return service.restore_action(action_id)
            finally:
                repository.close()

        def done(restored: bool) -> None:
            if not restored:
                QMessageBox.warning(self, "Restore failed", "Could not restore this file.")
            self.main_window.reload_data()
            self._rebuild()

        self._run_action("Restore", work, done, "restoring file")

    def _empty_quarantine(self, count: int, size: int) -> None:
        if not _destructive_confirm(
            self,
            "Delete permanently",
            f"Permanently delete {_count(count, 'file')} ({_size_text(size)}) from quarantine?",
            "Delete permanently",
            "This cannot be undone.",
        ):
            return
        protected = self.main_window.config.actions.protected_paths
        db_path = self.main_window.repository.db_path

        def work() -> dict[str, Any]:
            repository = DatabaseRepository(db_path)
            try:
                service = ActionService(repository, protected)
                return service.empty_quarantine()
            finally:
                repository.close()

        def done(result: dict[str, Any]) -> None:
            _completion_message(
                self,
                "Quarantine emptied",
                "Quarantine emptied",
                f"Deleted: {result['deleted']}\nFailed: {result['failed']}",
            )
            self.main_window.reload_data()
            self._rebuild()

        self._run_action("Empty quarantine", work, done, "deleting quarantined files")


class HiddenPairsDialog(QDialog):
    """Manage hidden matches — restore one, a selection, or a filtered batch."""

    # Undoing rows one at a time shifts every row below it, so a large bulk
    # undo is cheaper to pay for by re-reading the table than by 3,000
    # removeRow calls. Under this many, removing them in place is free.
    _BULK_RELOAD_THRESHOLD = 40

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.main_window = window
        self._row_items: list[dict[str, Any]] = []
        self.setWindowTitle("Hidden matches")
        self.resize(1100, 560)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 12)
        outer.setSpacing(10)
        header = QHBoxLayout()
        title = QLabel("Hidden matches")
        title.setFont(font_px(20, 600))
        title.setStyleSheet(f"color:{token('text')}")
        header.addWidget(title)
        self._count_chip = CountChip(0)
        header.addWidget(self._count_chip)
        header.addStretch(1)
        outer.addLayout(header)
        intro = QLabel(
            "Hidden matches stay out of this and every future scan. "
            "Select one or more to show them again."
        )
        intro.setWordWrap(True)
        intro.setFont(font_px(11, 400))
        intro.setStyleSheet(f"color:{token('text_muted')}")
        outer.addWidget(intro)
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self._filter = QLineEdit()
        self._filter.setPlaceholderText("Filter hidden matches")
        self._filter.setAccessibleName("Filter hidden matches")
        self._filter.setClearButtonEnabled(True)
        hidden_filter_advance = self._filter.fontMetrics().horizontalAdvance(
            "Filter hidden matches"
        )
        self._filter.setMinimumWidth(hidden_filter_advance + 32)
        self._filter.setMaximumWidth(max(340, hidden_filter_advance + 44))
        self._filter.textChanged.connect(self._apply_filter)
        filter_row.addWidget(self._filter)
        self._reason_filter = QComboBox()
        self._reason_filter.setAccessibleName("Filter hidden matches by reason")
        self._reason_filter.addItem("All reasons", "all")
        self._reason_filter.addItem("Keep duplicates", DISMISS_REASON_KEEP_DUPLICATES)
        self._reason_filter.addItem("False positive", DISMISS_REASON_FALSE_POSITIVE)
        self._reason_filter.addItem("Not recorded", "none")
        self._reason_filter.setStyleSheet(
            f"QComboBox{{background:{token('surface_raised')};color:{token('text')};"
            f"border:1px solid {token('border')};border-radius:5px;padding:2px 6px;}}"
            f"QComboBox QAbstractItemView{{background:{token('surface_raised')};"
            f"color:{token('text')};selection-background-color:{token('accent')};"
            f"selection-color:{token('accent_fg')};}}"
        )
        self._reason_filter.currentIndexChanged.connect(
            lambda _index: self._apply_filter(self._filter.text())
        )
        filter_row.addWidget(self._reason_filter)
        self._filter_count = QLabel("")
        self._filter_count.setFont(font_px(11, 400))
        self._filter_count.setStyleSheet(f"color:{token('text_muted')}")
        filter_row.addWidget(self._filter_count)
        filter_row.addStretch(1)
        outer.addLayout(filter_row)
        # The table stays, with its headers, because a filter that matches
        # nothing is a different answer from "you have never hidden a match"
        self._hint = QLabel("")
        self._hint.setWordWrap(True)
        self._hint.setFont(font_px(12, 400))
        self._hint.setStyleSheet(f"color:{token('text_muted')}")
        outer.addWidget(self._hint)
        self._empty_state = EmptyState(
            "eye",
            "No hidden matches",
            "Matches you hide in Results appear here.",
        )
        self._empty_state.hide()
        outer.addWidget(self._empty_state, 1)
        # A real table renders ~1,500 rows instantly where stacked row
        # widgets made the dialog sluggish to open — and filters for free.
        # The two-line cells are delegates, not widgets, for the same reason.
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Select", "File A", "File B", "Reason", "Hidden", "Action"]
        )
        header_view = self.table.horizontalHeader()
        header_view.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        header_view.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setMouseTracking(True)
        self.table.viewport().installEventFilter(self)
        # The per-row action is a link cell, and the rows carry no widgets;
        # the table itself answers Enter (act on the current cell) and Space
        # (toggle its checkbox) so the row action is not mouse-only.
        self.table.installEventFilter(self)
        self.table.setAccessibleName("Hidden matches")
        self.table.setItemDelegateForColumn(1, TwoLineDelegate())
        self.table.setItemDelegateForColumn(2, TwoLineDelegate())
        self.table.setItemDelegateForColumn(4, TwoLineDelegate())
        self.table.setItemDelegateForColumn(5, ActionLinkDelegate())
        self.table.cellClicked.connect(self._on_cell_clicked)
        self.table.itemChanged.connect(self._on_item_changed)
        outer.addWidget(self.table, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self._undo_selected = QPushButton("Show selected")
        apply_button_role(self._undo_selected, "secondary")
        self._undo_selected.setEnabled(False)
        self._undo_selected.clicked.connect(self._undismiss_selection)
        actions.addWidget(self._undo_selected)
        self._undo_shown = QPushButton("Show all…")
        apply_button_role(self._undo_shown, "ghost")
        self._undo_shown.setToolTip(
            "Show every row the filter currently shows — the way back from Hide all matching."
        )
        self._undo_shown.clicked.connect(self._undismiss_shown)
        actions.addWidget(self._undo_shown)
        actions.addStretch(1)
        close = QPushButton("Close")
        apply_button_role(close, "secondary")
        close.clicked.connect(self.accept)
        actions.addWidget(close)
        outer.addLayout(actions)
        self._rebuild()

    def _rebuild(self) -> None:
        # Thousands of rows are normal here, so nothing per row may be a
        # widget: a QPushButton each cost 170 ms to build and another 300 ms
        # to lay out, and the action is a link cell now.
        items = self.main_window.repository.get_dismissed_items()
        keys = [key for item in items for key in item["member_keys"]]
        display = self.main_window.repository.get_display_paths_for_keys(keys)
        self._row_items = []
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.setRowCount(len(items))
        for r, item in enumerate(items):
            key_a, key_b = item["key_a"], item["key_b"]
            display_a = display.get(key_a, key_a)
            display_b = display.get(key_b, key_b)
            name_a, name_b = Path(display_a).name, Path(display_b).name
            folder_a, folder_b = str(Path(display_a).parent), str(Path(display_b).parent)
            joined = f"{display_a}\n{display_b}"
            select = QTableWidgetItem()
            select.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsSelectable
            )
            select.setCheckState(Qt.CheckState.Unchecked)
            select.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            # A checkbox has no text to announce; name what checking it does
            select.setData(
                Qt.ItemDataRole.AccessibleTextRole,
                f"Show {name_a} and {name_b} again",
            )
            self.table.setItem(r, 0, select)
            a_cell = QTableWidgetItem(name_a)
            a_cell.setData(Qt.ItemDataRole.UserRole + 1, name_a)
            a_cell.setData(Qt.ItemDataRole.UserRole + 2, folder_a)
            a_cell.setToolTip(display_a)
            self.table.setItem(r, 1, a_cell)
            second = name_b
            if len(item["member_keys"]) > 2:
                second += f"  ⇄  +{len(item['member_keys']) - 2} more"
            b_cell = QTableWidgetItem(second)
            b_cell.setData(Qt.ItemDataRole.UserRole + 1, name_b)
            b_cell.setData(
                Qt.ItemDataRole.UserRole + 2,
                folder_b
                + (
                    f"  ·  +{len(item['member_keys']) - 2} more"
                    if len(item["member_keys"]) > 2
                    else ""
                ),
            )
            b_cell.setToolTip(display_b)
            self.table.setItem(r, 2, b_cell)
            reason_text = _dismiss_reason_text(item.get("reason"))
            reason_cell = QTableWidgetItem(reason_text)
            reason_cell.setToolTip(
                "Recorded when the match was hidden."
                if item.get("reason")
                else "Hidden before reasons were recorded."
            )
            self.table.setItem(r, 3, reason_cell)
            stamp = datetime.fromisoformat(item["created_at"]).astimezone()
            when = stamp.strftime("%d %b %Y %H:%M")
            date_cell = QTableWidgetItem(when)
            date_cell.setData(Qt.ItemDataRole.UserRole + 1, stamp.strftime("%d %b %Y"))
            date_cell.setData(Qt.ItemDataRole.UserRole + 2, stamp.strftime("%H:%M"))
            date_cell.setToolTip(f"{when}\n\nClick to filter by this time")
            self.table.setItem(r, 4, date_cell)
            action = QTableWidgetItem("Show again")
            action.setData(Qt.ItemDataRole.AccessibleTextRole, "Show again")
            action.setToolTip(f"{joined}\n\nClick to show this match again")
            self.table.setItem(r, 5, action)
            for c in (1, 2):
                cell = self.table.item(r, c)
                if cell is not None:
                    cell.setToolTip(joined)
            self.table.setRowHeight(r, 40)
            # The date is searchable exactly as shown — with the year — and
            # in ISO form. After one "Hide all matching" every row shares a
            # timestamp, and this is how that batch is told apart. The reason
            # is searchable too, so the text filter and the reason dropdown
            # agree about what a row says.
            item["_search"] = (
                f"{joined}\n{reason_text}\n{when}\n{stamp.isoformat()}\n"
                f"{item.get('created_at', '')}"
            ).lower()
            self._row_items.append(item)
        self.table.blockSignals(False)
        self._count_chip.set_count(len(items))
        self._apply_filter(self._filter.text())
        self._update_bulk_buttons()

    def _reason_filter_value(self) -> str:
        value = self._reason_filter.currentData()
        return str(value) if value is not None else "all"

    def _matches(self, item: dict[str, Any], needle: str, reason: str) -> bool:
        """Whether one row passes both the text filter and the reason filter."""
        if needle and needle not in item["_search"]:
            return False
        if reason == "all":
            return True
        if reason == "none":
            return not item.get("reason")
        return item.get("reason") == reason

    def _apply_filter(self, text: str) -> None:
        needle = text.lower()
        reason = self._reason_filter_value()
        shown = 0
        for r, item in enumerate(self._row_items):
            hidden = not self._matches(item, needle, reason)
            self.table.setRowHidden(r, hidden)
            if not hidden:
                shown += 1
        total = len(self._row_items)
        if getattr(self, "_filter_count", None) is not None:
            self._filter_count.setText(f"{shown:,} shown" if total else "")
        if getattr(self, "_hint", None) is not None:
            if not total:
                self._hint.setText("")
                self._hint.setVisible(False)
                self.table.setVisible(False)
                self._filter.setVisible(False)
                self._reason_filter.setVisible(False)
                self._filter_count.setVisible(False)
                self._empty_state.setVisible(True)
            else:
                self._empty_state.setVisible(False)
                self.table.setVisible(True)
                self._filter.setVisible(True)
                self._reason_filter.setVisible(True)
                self._filter_count.setVisible(True)
                self._hint.setText("" if shown else "No matches.")
                self._hint.setVisible(bool(self._hint.text()))
        self._update_bulk_buttons()

    def _visible_items(self) -> list[dict[str, Any]]:
        """The rows the filters currently show — what a bulk undo would take."""
        needle = self._filter.text().lower()
        reason = self._reason_filter_value()
        return [item for item in self._row_items if self._matches(item, needle, reason)]

    def _selected_rows(self) -> list[int]:
        rows: list[int] = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                rows.append(row)
        return rows

    def _update_bulk_buttons(self) -> None:
        selected = len(self._selected_rows())
        self._undo_selected.setEnabled(selected > 0)
        self._undo_selected.setText(
            f"Show {_count(selected, 'match', 'matches')}" if selected else "Show selected"
        )
        shown = len(self._visible_items())
        self._undo_shown.setEnabled(shown > 0)
        # "Show all 1 match…" reads as a choice; "Show all 1 matches…" reads
        # as a bug, and this dialog can hold exactly one row
        self._undo_shown.setText(
            f"Show all {_count(shown, 'match', 'matches')}…" if shown else "Show all…"
        )

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        row = item.row()
        if item.checkState() == Qt.CheckState.Checked:
            tint = QColor(token("accent"))
            tint.setAlpha(34)
        else:
            tint = None
        for col in range(1, 6):
            cell = self.table.item(row, col)
            if cell is not None:
                cell.setData(Qt.ItemDataRole.BackgroundRole, tint)
        self._update_bulk_buttons()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.table and event.type() == QEvent.Type.KeyPress:
            assert isinstance(event, QKeyEvent)
            row, column = self.table.currentRow(), self.table.currentColumn()
            if row >= 0 and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                # Enter acts on the current cell exactly like a click on it
                self._on_cell_clicked(row, column)
                return True
            if row >= 0 and event.key() == Qt.Key.Key_Space:
                if column == 0:
                    item = self.table.item(row, 0)
                    if item is not None:
                        checked = item.checkState() == Qt.CheckState.Checked
                        item.setCheckState(
                            Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked
                        )
                    return True
                if column == 5:
                    self._on_cell_clicked(row, column)
                    return True
        if watched is self.table.viewport() and event.type() == QEvent.Type.MouseMove:
            assert isinstance(event, QMouseEvent)
            index = self.table.indexAt(event.position().toPoint())
            if index.isValid() and index.column() == 5:
                self.table.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.table.viewport().unsetCursor()
        elif watched is self.table.viewport() and event.type() == QEvent.Type.Leave:
            self.table.viewport().unsetCursor()
        return super().eventFilter(watched, event)

    def _on_cell_clicked(self, row: int, column: int) -> None:
        if not 0 <= row < len(self._row_items):
            return
        if column == 5:
            self._undismiss_many([self._row_items[row]])
        elif column == 4:
            # The pairs of one bulk hide share a timestamp, so filtering by
            # it is how one batch is told from another — one click beats typing
            cell = self.table.item(row, 4)
            if cell is not None:
                self._filter.setText(cell.text())

    def _undismiss_selection(self) -> None:
        rows = [r for r in self._selected_rows() if r < len(self._row_items)]
        if rows:
            self._undismiss_many([self._row_items[r] for r in rows])

    def _undismiss_shown(self) -> None:
        items = self._visible_items()
        if not items:
            return
        answer = QMessageBox.question(
            self,
            "Show all shown",
            f"Show {_count(len(items), 'match', 'matches')} again?\n\n"
            "They will be reported again by the next scan of these folders.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._undismiss_many(items)

    def _undismiss_many(self, items: list[dict[str, Any]]) -> None:
        """Undo these dismissals with one review rebuild, however many there are."""
        mw = self.main_window
        repo = mw.repository
        withdrawn: list[tuple[str, str, tuple[str, str] | None]] = []
        done: list[dict[str, Any]] = []
        try:
            for item in items:
                # Only pairs remain — groups were removed from the model
                if item["kind"] != "pair":
                    continue
                key_a, key_b = item["key_a"], item["key_b"]
                # What each dismissal implied has to be read before the row goes:
                # afterwards nothing ties those paths to those contents
                content = mw.content_pair_for_paths(key_a, key_b)
                repo.undismiss_pair(key_a, key_b)
                withdrawn.append((key_a, key_b, content))
                done.append(item)
            repo.commit()
        except sqlite3.OperationalError as exc:
            # Without this the write failed silently and the buttons looked
            # dead while a scan held the database lock.
            repo.rollback()
            logger.warning("Could not restore hidden matches: %s", exc)
            QMessageBox.warning(
                self,
                "Could not show matches",
                "The database is busy. A scan may be saving its progress.\n\n"
                "Wait a moment and try again.",
            )
            return
        # Every row is deleted before any content pair is withdrawn, so two
        # dismissals of the same contents both count as gone
        mw.withdraw_dismissals(withdrawn)
        self._drop_rows({id(item) for item in done})

    def _drop_rows(self, dropped: set[int]) -> None:
        rows = [r for r, item in enumerate(self._row_items) if id(item) in dropped]
        if not rows:
            return
        if len(rows) > self._BULK_RELOAD_THRESHOLD:
            self._rebuild()
            return
        for r in sorted(rows, reverse=True):
            self.table.removeRow(r)
            self._row_items.pop(r)
        self._count_chip.set_count(len(self._row_items))
        self._apply_filter(self._filter.text())
