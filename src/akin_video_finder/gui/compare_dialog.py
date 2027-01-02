"""Side-by-side Compare dialog for one pair of files."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Any, override

from PySide6.QtCore import QEvent, QRect, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from akin_video_finder.gui.cards import (
    CARD_MAX_WIDTH,
    SHEET_ASPECT,
    SHEET_MAX_HEIGHT,
    FileCard,
)
from akin_video_finder.gui.dialogs import _HIDDEN_MATCHES_BODY, PairDetailsDialog
from akin_video_finder.gui.formatting import (
    _CLASS_LABELS,
    _count,
    _dismiss_reason_text,
    _match_color,
)
from akin_video_finder.gui.theme import apply_button_role, font_px, tabular_font, token
from akin_video_finder.gui.widgets import BackdropBlur, EmptyState, KeyedButton
from akin_video_finder.persistence.repository import (
    DISMISS_REASON_FALSE_POSITIVE,
    DISMISS_REASON_KEEP_DUPLICATES,
)

if TYPE_CHECKING:
    from akin_video_finder.gui.main_window import MainWindow

_COMPARE_PAIR_WIDTH = 2 * CARD_MAX_WIDTH + 12 + 16


# How far back Compare's C key can undo marks and hides in one session.
# Only the last action is realistically reached; the bound keeps a long
# triage session from growing a list nobody will ever traverse.
_COMPARE_UNDO_DEPTH = 100


def _first_visible_box(spans: list[tuple[int, int]], offset: int, height: int) -> int | None:
    """Index of the box that fills most of a viewport at ``offset``.

    ``spans`` are ``(top, bottom)`` in the scroll content's coordinates.
    The box with the largest visible height wins, so a sliver of the
    previous box left at the top of the viewport does not outrank the pair
    that fills the screen. Ties go to the topmost box, which is the one a
    reader reaches first. With no intersection the viewport is either in
    the gap between two boxes — the next box is the one about to be read —
    or past the last one, where nothing else can be shown. The first box
    at or below the offset answers both, and the last box when there is
    none.
    """
    if not spans:
        return None
    bottom = offset + height
    best_index: int | None = None
    best_visible = 0
    for i, (top, end) in enumerate(spans):
        visible = min(end, bottom) - max(top, offset)
        if visible > best_visible:
            best_visible = visible
            best_index = i
    if best_index is not None:
        return best_index
    for i, (top, _end) in enumerate(spans):
        if top >= offset:
            return i
    return len(spans) - 1


class CompareDialog(QDialog):
    """Side-by-side pair triage — sheets at readable size, one keystroke
    per outcome (←/→ move, 1 keep duplicates, 2 false positive, F toggles
    the left copy's removal mark, G toggles the right, C undo, Esc close).
    Decisions write through the main window so Result stays in sync; a
    single rebuild happens on close."""

    def __init__(self, window: MainWindow, start_pair: dict[str, Any] | None = None) -> None:
        super().__init__(window)
        self.mw = window
        # The pair the review page had in view when Compare was opened —
        # the dialog starts there instead of at the first pair, so a
        # reviewer scrolling to a specific pair does not lose it
        self._start_pair = start_pair
        self._dialog_cards: list[FileCard] = []
        # Marks and hides are one-key actions, so a wrong one must be one key
        # back. The stack holds what each action replaced, not a second copy
        # of the decision state.
        self._undo_history: list[dict[str, Any]] = []
        self._feedback_timer = QTimer(self)
        self._feedback_timer.setSingleShot(True)
        self._feedback_timer.timeout.connect(self._clear_feedback)
        # The blurred copy of the page behind this window; built on first show
        self._backdrop: BackdropBlur | None = None
        # Settled sheet height of the pair on screen. Changing the pair
        # does not resize the window, so the next pair reuses it instead
        # of re-deriving the layout through two deferred passes
        self._image_height = 0
        self._scan_id = window.scan_id
        # Mirror the Result list exactly — same path/match filters, sort, and
        # hide-decided choice — so pair 1 here is the pair the user sees first
        # there
        self.pairs = window._sorted_shown_pairs()
        self._pair_total = len(self.pairs)
        self.index = self._index_of_pair(start_pair)
        self.dirty = False
        self._file_ids: list[int] = []
        self.setWindowTitle("Compare pairs")
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowMinimizeButtonHint
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 6)
        layout.setSpacing(6)

        self._stack = QStackedWidget()
        self._content = QWidget()
        content_layout = QVBoxLayout(self._content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(8)

        header_widget = QWidget()
        self._header_widget = header_widget
        header_row = QHBoxLayout(header_widget)
        header_row.setContentsMargins(10, 6, 10, 0)
        header_row.setSpacing(8)
        self.header = QLabel()
        self.header.setFont(font_px(14, 600))
        self.header.setStyleSheet(f"color:{token('text')}")
        header_row.addWidget(self.header)
        self.class_label = QLabel()
        self.class_label.setFont(font_px(12, 600))
        self.class_label.setStyleSheet(f"color:{token('text_secondary')}")
        header_row.addWidget(self.class_label)
        self.pct_label = QLabel()
        self.pct_label.setFont(tabular_font(font_px(12, 600)))
        header_row.addWidget(self.pct_label)
        header_row.addStretch(1)
        self.marked_button = KeyedButton(
            "Marked files", "M", "right", "secondary", label_weight=400
        )
        self.marked_button.setToolTip("No files are marked for removal yet")
        self.marked_button.setAccessibleName("Marked files")
        self.marked_button.setEnabled(False)
        self.marked_button.clicked.connect(self._open_marked_files)
        header_row.addWidget(self.marked_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.close_button = KeyedButton("Close", "Esc", "right", "secondary", label_weight=400)
        self.close_button.setToolTip("Close (Esc)")
        self.close_button.setAccessibleName("Close compare")
        self.close_button.clicked.connect(self.reject)
        header_row.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignVCenter)
        content_layout.addWidget(header_widget)

        # Each side hosts a real FileCard — identical layout, sheet
        # loading, metric diffing, and decision buttons as the list
        self._holders: list[QWidget] = []
        # Kept on the dialog: _fit_to_screen needs the gap between the two
        # holders to derive the card width the window will give them.
        self._panels = QHBoxLayout()
        self._panels.setSpacing(12)
        panels = self._panels
        for _ in range(2):
            holder = QWidget()
            col = QVBoxLayout(holder)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(0)
            col.setAlignment(Qt.AlignmentFlag.AlignTop)
            panels.addWidget(holder, 1)
            self._holders.append(holder)
        content_layout.addLayout(panels)

        self.evidence_row = QFrame()
        self.evidence_row.setObjectName("evidenceRow")
        self.evidence_row.setStyleSheet(
            f"QFrame#evidenceRow{{background:{token('surface_raised')};border-radius:6px;}}"
        )
        evidence_layout = QHBoxLayout(self.evidence_row)
        evidence_layout.setContentsMargins(10, 6, 8, 6)
        evidence_layout.setSpacing(8)
        self.evidence_title = QLabel("Why this pair")
        self.evidence_title.setFont(font_px(11, 600))
        self.evidence_title.setStyleSheet(f"color:{token('text_secondary')}")
        evidence_layout.addWidget(self.evidence_title)
        self.evidence_label = QLabel()
        self.evidence_label.setFont(font_px(11, 400))
        self.evidence_label.setStyleSheet(f"color:{token('text_secondary')}")
        evidence_layout.addWidget(self.evidence_label, 1)
        self.details_button = QPushButton("Details")
        apply_button_role(self.details_button, "link")
        self.details_button.setAccessibleName("Show pair details")
        self.details_button.setToolTip("Raw metrics and evidence for this pair")
        self.details_button.clicked.connect(self._show_current_details)
        evidence_layout.addWidget(self.details_button)
        content_layout.addWidget(self.evidence_row)

        self._footer_widget = QWidget()
        footer_outer = QVBoxLayout(self._footer_widget)
        footer_outer.setContentsMargins(0, 0, 0, 0)
        footer_outer.setSpacing(2)
        # The keyboard legend used to sit here and repeat what every button
        # already carries on its keycap; the footer is the actions alone.
        hint_row = QHBoxLayout()
        hint_row.setContentsMargins(0, 0, 0, 0)
        hint_row.setSpacing(8)
        hint_row.addStretch(1)
        # A pair swap can land on images identical to the ones that just
        # left, so every key that changes pair or state says what it did.
        self.status_label = QLabel("")
        self.status_label.setFont(font_px(10, 600))
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.status_label.setMinimumWidth(220)
        hint_row.addWidget(self.status_label, 0)
        footer_outer.addLayout(hint_row)
        footer = QHBoxLayout()
        footer.setContentsMargins(10, 4, 10, 0)
        self.prev_button = KeyedButton("Prev", "←", "left", "secondary", label_weight=400)
        self.prev_button.setAccessibleName("Previous pair")
        self.prev_button.clicked.connect(lambda: self._move(-1))
        self.next_button = KeyedButton("Next", "→", "right", "secondary", label_weight=400)
        self.next_button.setAccessibleName("Next pair")
        self.next_button.clicked.connect(lambda: self._move(1))
        self.undo_button = KeyedButton("Undo", "C", "right", "ghost", label_weight=400)
        self.undo_button.setToolTip("Undo the last mark or hide in this window (C)")
        self.undo_button.setAccessibleName("Undo last action")
        self.undo_button.clicked.connect(self._undo_last)
        self.keep_duplicates_button = KeyedButton(
            "Keep duplicates", "1", "left", "secondary", label_weight=400
        )
        self.keep_duplicates_button.setToolTip(
            "These are duplicates; keep both copies. Hide this pair from this "
            "and every future scan."
        )
        self.keep_duplicates_button.setAccessibleName("Keep duplicates, hide from all scans")
        self.keep_duplicates_button.clicked.connect(
            lambda: self._hide(DISMISS_REASON_KEEP_DUPLICATES)
        )
        self.false_positive_button = KeyedButton(
            "False positive", "2", "left", "secondary", label_weight=400
        )
        self.false_positive_button.setToolTip(
            "These are not duplicates. Hide this pair from this and every future scan."
        )
        self.false_positive_button.setAccessibleName("False positive, hide from all scans")
        self.false_positive_button.clicked.connect(
            lambda: self._hide(DISMISS_REASON_FALSE_POSITIVE)
        )
        footer.addWidget(self.prev_button)
        footer.addStretch(1)
        footer.addWidget(self.undo_button)
        footer.addWidget(self.keep_duplicates_button)
        footer.addWidget(self.false_positive_button)
        footer.addStretch(1)
        footer.addWidget(self.next_button)
        footer_outer.addLayout(footer)
        content_layout.addWidget(self._footer_widget)
        content_layout.addStretch(1)

        self._empty = EmptyState(
            "check",
            "All pairs reviewed",
            "",
            icon_color=token("success"),
        )
        self._empty.add_action("Go to Scan", "primary", self._go_to_scan)
        self._empty.add_action("Review hidden matches", "secondary", self._review_hidden_from_empty)
        self._stack.addWidget(self._content)
        self._stack.addWidget(self._empty)
        layout.addWidget(self._stack, 1)

        # Window-scoped shortcuts fire regardless of which child widget
        # has focus — plain keyPressEvent loses arrow keys to button
        # focus navigation. Space is deliberately not bound: it activates
        # the focused control, the way it does everywhere else, and →/←
        # already page through the pairs.
        for key, slot in (
            (Qt.Key.Key_Right, lambda: self._move(1)),
            (Qt.Key.Key_Left, lambda: self._move(-1)),
            (Qt.Key.Key_1, lambda: self._hide(DISMISS_REASON_KEEP_DUPLICATES)),
            (Qt.Key.Key_2, lambda: self._hide(DISMISS_REASON_FALSE_POSITIVE)),
            (Qt.Key.Key_F, lambda: self._remove_side(0)),
            (Qt.Key.Key_G, lambda: self._remove_side(1)),
            (Qt.Key.Key_M, self._open_marked_files),
            (Qt.Key.Key_C, self._undo_last),
        ):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.ShortcutContext.WindowShortcut)
            if key in (Qt.Key.Key_F, Qt.Key.Key_G):
                # These keys toggle a decision; a held key must not flip it
                # back and forth.
                sc.setAutoRepeat(False)
            sc.activated.connect(slot)

        self._show()
        self._update_marked_button()
        self._fit_to_screen()
        # Start where the reviewer acts: a dialog with no focus anchor is
        # unreachable for assistive technology, and Next is the main action.
        if self.pairs:
            self.next_button.setFocus()

    def _screen_available(self) -> QRect | None:
        """The usable area of the one screen the dialog opens on.

        ``window.screen()`` follows the main window, which is where the
        reviewer clicked Compare. The virtual desktop is deliberately not
        used: two monitors add their widths up, and a dialog fitted to that
        would open across the bezel, larger than either screen.
        """
        screen = self.mw.screen() or QApplication.primaryScreen()
        return screen.availableGeometry() if screen is not None else None

    def _fit_to_screen(self) -> None:
        """Open at the pair's size: the monitor's width, the content's height.

        The sheets are the evidence, and they scale with the card's width.
        The old 1500 px cap shrank each sheet to a thumbnail while plenty of
        screen sat unused. The width now fills the available width of the
        monitor the dialog opens on, up to the two-native-sheet width, so a
        wide monitor shows the largest pair it can and an ultrawide keeps the
        pair together instead of spreading it across the screen. The height
        is measured from the laid-out content: a wider card is a taller
        sheet. The window is centred vertically with nothing cropped.
        """
        available = self._screen_available()
        if available is None:
            self.resize(_COMPARE_PAIR_WIDTH, 760)
            return
        width = min(_COMPARE_PAIR_WIDTH, available.width())
        dialog_layout = self.layout()
        assert dialog_layout is not None
        margins = dialog_layout.contentsMargins()
        # Set the sheet heights arithmetically instead of asking the cards
        # after a layout pass: a hidden dialog's layout does not hand child
        # widgets their geometry, so the width the cards would report is
        # still the placeholder's. Sizes are computed from the width this
        # window will have once shown.
        card_width = min(
            CARD_MAX_WIDTH,
            max(
                0,
                (width - margins.left() - margins.right() - self._panels.spacing()) // 2,
            ),
        )
        for card in self._dialog_cards:
            card_layout = card.layout()
            assert card_layout is not None
            card_margins = card_layout.contentsMargins()
            inner = card_width - card_margins.left() - card_margins.right()
            card.image_label.setFixedHeight(min(int(inner * SHEET_ASPECT), SHEET_MAX_HEIGHT))
        needed = self._content_height() + margins.top() + margins.bottom()
        height = min(max(needed, 560), available.height())
        self.resize(width, height)
        self.move(
            available.x() + (available.width() - width) // 2,
            available.y() + (available.height() - height) // 2,
        )

    def _content_height(self) -> int:
        """Height the header, cards, evidence strip and footer need.

        Measured from the parts' own size hints: a hidden dialog's layouts
        cache the nested size hint from before the cards had a sheet — the
        holder reported 0 px until the window was shown — so the stacked
        layout's own ``sizeHint`` understates the pair's height.
        """
        layout = self._content.layout()
        assert layout is not None
        margins = layout.contentsMargins()
        heights = [self._header_widget.sizeHint().height()]
        if self._dialog_cards:
            heights.append(max(card.sizeHint().height() for card in self._dialog_cards))
        if not self.evidence_row.isHidden():
            heights.append(self.evidence_row.sizeHint().height())
        heights.append(self._footer_widget.sizeHint().height())
        return (
            sum(heights) + layout.spacing() * (len(heights) - 1) + margins.top() + margins.bottom()
        )

    @override
    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        if self._backdrop is None:
            self._backdrop = BackdropBlur(self.mw)
        self._backdrop.refresh()

    @override
    def hideEvent(self, event: Any) -> None:
        if self._backdrop is not None:
            self._backdrop.hide()
        super().hideEvent(event)

    @override
    def changeEvent(self, event: Any) -> None:
        if event.type() == QEvent.Type.WindowStateChange and self._backdrop is not None:
            if self.isMinimized():
                self._backdrop.hide()
            elif self.isVisible():
                self._backdrop.refresh()
        super().changeEvent(event)

    def _stale(self) -> bool:
        """A scan finishing mid-dialog rebuilds files/cards — the pair
        snapshot belongs to the old scan; close rather than write
        decisions against the new scan's ids."""
        if self.mw.scan_id != self._scan_id:
            self.reject()
            return True
        return False

    def _index_of_pair(self, comparison: dict[str, Any] | None) -> int:
        """Position of ``comparison`` in this dialog's own list, or 0.

        The dialog filters and sorts differently from the review page
        (Hide reviewed drops pairs the page still shows), so the pair in
        view can legitimately be absent. Starting at the first pair is the
        honest fallback: better than guessing a neighbour.
        """
        if comparison is None:
            return 0
        wanted = {comparison.get("file_a_id"), comparison.get("file_b_id")}
        for i, c in enumerate(self.pairs):
            if {c.get("file_a_id"), c.get("file_b_id")} == wanted:
                return i
        return 0

    def _release_cards(self) -> None:
        """Deregister and delete the two current cards — mw.cards must
        not keep wrappers for dead C++ objects."""
        heights = []
        for card in self._dialog_cards:
            with contextlib.suppress(RuntimeError):
                heights.append(card.image_label.height())
        if heights:
            self._image_height = max(heights)  # the pair's settled sheet height
        self._dialog_cards = []
        for holder in self._holders:
            layout = holder.layout()
            while layout is not None and (item := layout.takeAt(0)):
                if w := item.widget():
                    # Only FileCards are registered — key badges are
                    # plain QLabels with no file_row
                    if isinstance(w, FileCard):
                        bucket = self.mw.cards.get(w.file_row["id"])
                        if bucket and w in bucket:
                            bucket.remove(w)
                    w.deleteLater()

    def _show(self) -> None:
        # A pair swap rebuilds both cards, so the control that had focus is
        # gone by the time the new ones exist; remember where it was and put
        # focus back on the same side and role.
        focus_slot = self._card_focus_slot()
        self._release_cards()
        if self._stale():
            return
        if not self.pairs:
            self._file_ids = []
            marked = sum(1 for decision in self.mw.decisions.values() if decision == "remove")
            self._empty.body_label.setText(
                f"{_count(self._pair_total, 'pair')} checked · "
                f"{_count(marked, 'file')} marked for removal. "
                f"{_HIDDEN_MATCHES_BODY}"
            )
            self._stack.setCurrentWidget(self._empty)
            return
        self._stack.setCurrentWidget(self._content)
        self.index = max(0, min(self.index, len(self.pairs) - 1))
        # Prefetch BEFORE this pair's cards request their sheets on first
        # paint — the queue is newest-first, so older (prefetch) seqs lose
        # the priority race and current-pair renders go first
        self._prefetch()
        c = self.pairs[self.index]
        fraction = float(c["match_fraction"] or 0.0)
        self.header.setText(f"Pair {self.index + 1} of {len(self.pairs)}")
        class_label = _CLASS_LABELS.get(
            str(c.get("classification") or ""),
            str(c.get("classification") or "Match"),
        )
        self.class_label.setText(class_label)
        self.pct_label.setText(f"{fraction * 100:.2f}% frame match")
        self.pct_label.setStyleSheet(
            f"color:{_match_color(fraction, self.mw.config.matching.possible_threshold)}"
        )
        rows = [
            self.mw.files.get(c["file_a_id"]),
            self.mw.files.get(c["file_b_id"]),
        ]
        if not all(rows):
            # File vanished between scans — drop the pair and move on
            self.pairs.pop(self.index)
            self._show()
            return
        assert rows[0] is not None and rows[1] is not None
        fa = rows[0]
        fb = rows[1]
        evidence = self.mw._evidence_sentence(c)
        self.evidence_label.setText(evidence)
        self.evidence_row.setVisible(bool(evidence))
        self._file_ids = [fa["id"], fb["id"]]
        peers = [
            (fa, self.mw.probes.get(fa["id"]) or {}),
            (fb, self.mw.probes.get(fb["id"]) or {}),
        ]
        self._dialog_cards = []
        keeper_id, reasons, tie_label = self.mw._pair_keeper(
            peers,
            c["classification"],
        )
        for i, (f, probe) in enumerate(peers):
            # Full peers list like the Result grid — passing only the
            # other file leaves a single-element metric comparison and
            # the chips render permanently neutral
            card = FileCard(
                self.mw,
                f,
                probe,
                peers,
                keeper_id is not None and f["id"] != keeper_id,
                reasons.get(f["id"], []),
                tie_label,
                remove_key="F" if i == 0 else "G",
            )
            card.frame_requested.connect(
                lambda timestamp, comparison=c: self.mw._open_pair_frame(
                    comparison, timestamp, host=self.mw, cover=self
                )
            )
            # Undo is chronological for the card's own Mark button too, not
            # just for F/G; F/G apply directly and do not pass through here.
            card.decision_changed.connect(self._on_card_decision)
            # Same window as the previous pair, so the sheet slot keeps
            # its height — a card born at its minimum height painted the
            # placeholder for a frame at the wrong size on every swap
            if self._image_height:
                card.image_label.setFixedHeight(self._image_height)
            # Take a cached sheet now rather than on first paint: the
            # paint would draw the placeholder before the (synchronous)
            # cache hit resolved, flashing black on every pair change
            source_row = self.mw._sheet_source_row(f)
            cached = self.mw.sheet_loader.cached_sheet(source_row)
            if cached:
                card.set_sheet_from_cache(cached)
            self._dialog_cards.append(card)
            # Registering in mw.cards lets sheet_ready and
            # apply_decision updates reach the dialog's cards too
            self.mw.cards.setdefault(f["id"], []).append(card)
            holder_layout = self._holders[i].layout()
            if holder_layout is not None:
                holder_layout.addWidget(card, 0, Qt.AlignmentFlag.AlignTop)  # type: ignore[call-arg]
        self._set_focus_order()
        self._restore_card_focus(focus_slot)

    _CARD_FOCUS_ROLES = ("play", "remove")

    def _card_focus_slot(self) -> tuple[int, str] | None:
        """Which card control has focus, as ``(side, role)``."""
        focused = QApplication.focusWidget()
        for side, card in enumerate(getattr(self, "_dialog_cards", [])):
            for role in self._CARD_FOCUS_ROLES:
                if focused is self._card_control(card, role):
                    return side, role
        return None

    def _restore_card_focus(self, slot: tuple[int, str] | None) -> None:
        """Put focus back on the same control of the rebuilt cards."""
        if slot is None or not self._dialog_cards:
            return
        side = min(slot[0], len(self._dialog_cards) - 1)
        self._card_control(self._dialog_cards[side], slot[1]).setFocus()

    @staticmethod
    def _card_control(card: FileCard, role: str) -> QWidget:
        if role == "remove":
            return card.remove_button
        return card.image_label.play_button

    def _set_focus_order(self) -> None:
        """Chain Tab through the dialog in visual order.

        Header, then each card's controls, then the evidence link and the
        footer.  Every button in here used to be ``NoFocus`` and the keyboard
        was served by window shortcuts alone, which left assistive
        technology with no place to start reading the dialog.
        """
        chain: list[QWidget] = [self.close_button, self.marked_button]
        for card in self._dialog_cards:
            chain.extend(self._card_control(card, role) for role in self._CARD_FOCUS_ROLES)
        chain.extend(
            (
                self.details_button,
                self.prev_button,
                self.undo_button,
                self.keep_duplicates_button,
                self.false_positive_button,
                self.next_button,
            )
        )
        for first, second in zip(chain, chain[1:], strict=False):
            QWidget.setTabOrder(first, second)

    def _review_hidden_from_empty(self) -> None:
        self.done(0)
        QTimer.singleShot(0, self.mw._show_hidden_pairs_dialog)

    def _go_to_scan(self) -> None:
        self.done(0)
        QTimer.singleShot(0, self.mw._go_to_scan)

    def _show_current_details(self) -> None:
        if self.pairs and self._file_ids:
            index = max(0, min(self.index, len(self.pairs) - 1))
            details = PairDetailsDialog(self.mw, self.pairs[index], self)
            details.exec()
            details.deleteLater()

    def _prefetch(self, ahead: int = 6) -> None:
        """Warm the cache for upcoming pairs — by the time the user
        advances, the sheets are already rendered on disk.

        Only files that still need rendering are requested. Requesting a
        cached sheet makes the loader emit ``sheet_ready`` for an image
        the cards already show, and every one of those emits re-decodes
        the image on the UI thread — measured 74 ms of stall per pair
        change on a 12-file prefetch window.
        """
        loader = self.mw.sheet_loader
        asked: set[int] = set()
        for c in self.pairs[self.index + 1 : self.index + ahead + 1]:
            for fid in (c["file_a_id"], c["file_b_id"]):
                f = self.mw.files.get(fid)
                if f is None:
                    continue
                source_row = self.mw._sheet_source_row(f)
                if source_row["id"] in asked:
                    continue
                asked.add(source_row["id"])
                if loader.cached_sheet(source_row) is None:
                    loader.request(source_row, self.mw._duration(source_row["id"]), priority=1)

    def _move(self, delta: int, *, announce: bool = True) -> None:
        if not self.pairs:
            return
        self.index = (self.index + delta) % len(self.pairs)
        self._show()
        if announce:
            self._announce(f"Pair {self.index + 1} of {len(self.pairs)}")

    def _remove_side(self, side: int) -> None:
        """Toggle one named copy's removal mark — F is the left, G the right.

        The side belongs to the key, not to whichever card had focus, so a
        reviewer never has to check which copy the next G would take. A
        second press clears the mark. The pair stays on screen: the badge
        confirms the change, and → moves on.
        """
        if not self._file_ids or self._stale():
            return
        side = max(0, min(side, len(self._file_ids) - 1))
        side_name = "left" if side == 0 else "right"
        fid = self._file_ids[side]
        previous = self.mw.decisions.get(fid) or None
        decision = None if previous == "remove" else "remove"
        self._remember(
            {
                "kind": "decision",
                "file_id": fid,
                "previous": previous,
                "pair": self.pairs[self.index],
            }
        )
        self.mw.apply_decision(fid, decision)
        self.dirty = True
        self._update_marked_button()
        if decision == "remove":
            self._announce(
                f"✓ Marked {side_name} copy for removal · Pair {self.index + 1} of "
                f"{len(self.pairs)}",
                tone="success",
            )
        else:
            self._announce(
                f"Mark removed · {side_name} copy · Pair {self.index + 1} of {len(self.pairs)}",
                tone="muted",
            )

    def _on_card_decision(self, file_id: int, previous: Any, decision: Any) -> None:
        """Record a card-button decision so C can take it back.

        F/G apply through the window and never emit this; only the card's
        own Mark button does, so one action never enters the stack twice.
        """
        if not self.pairs:
            return
        self._remember(
            {
                "kind": "decision",
                "file_id": file_id,
                "previous": previous,
                "pair": self.pairs[self.index],
            }
        )
        self.dirty = True
        self._update_marked_button()
        side_name = "left" if self._file_ids and file_id == self._file_ids[0] else "right"
        if decision == "remove":
            self._announce(f"✓ Marked {side_name} copy for removal", tone="success")
        elif previous == "remove":
            self._announce(f"Mark removed · {side_name} copy", tone="muted")

    def _remember(self, action: dict[str, Any]) -> None:
        """Push one reversible action, keeping the stack bounded."""
        self._undo_history.append(action)
        del self._undo_history[:-_COMPARE_UNDO_DEPTH]

    def _undo_last(self) -> None:
        """Undo the last mark or hide made in this window.

        Undo navigates back to the pair it changed, so the evidence of the
        undo is on screen instead of a message alone. A pair hidden with
        1/2 comes back with its dismissal row removed, the same withdrawal
        the toast and Hidden matches use.
        """
        if self._stale():
            return
        if not self._undo_history:
            self._announce("Nothing to undo", tone="muted")
            return
        action = self._undo_history.pop()
        if action["kind"] == "decision":
            self.mw.apply_decision(action["file_id"], action["previous"])
            self.dirty = True
            self._update_marked_button()
            self._show_pair(action["pair"])
            self._announce("Undid mark" + self._pair_suffix(), tone="success")
            return
        mw = self.mw
        mw.repository.undismiss_pair(action["key_a"], action["key_b"])
        mw.repository.commit()
        mw.withdraw_dismissal(action["key_a"], action["key_b"], action["content"])
        pair = action["pair"]
        # Another path pair can still imply these same two contents (modes
        # of a mirror root); then the row is gone but the pair stays hidden.
        still_hidden = mw._pair_dismissed(pair)
        if not still_hidden and not any(p is pair for p in self.pairs):
            self.pairs.insert(min(action["index"], len(self.pairs)), pair)
        self.dirty = True
        self._show_pair(pair)
        if still_hidden:
            self._announce("Undid hide · still hidden by another copy", tone="muted")
        else:
            self._announce("Undid hide" + self._pair_suffix(), tone="success")

    def _show_pair(self, pair: dict[str, Any]) -> None:
        """Show the pair an undo changed, so the result is on screen."""
        for index, candidate in enumerate(self.pairs):
            if candidate is pair:
                self.index = index
                break
        self._show()

    def _pair_suffix(self) -> str:
        """``· Pair 3 of 12`` when a pair is on screen, else nothing."""
        if not self.pairs:
            return ""
        return f" · Pair {self.index + 1} of {len(self.pairs)}"

    def _announce(self, text: str, *, tone: str = "muted") -> None:
        """Say what a one-key action just did, then fade the line out.

        1/2 and the arrows land on another pair whose images may be
        identical to the last one; without a line naming the action, a
        successful click and a missed one look the same.
        """
        color = token("success_text" if tone == "success" else "text_muted")
        self.status_label.setStyleSheet(f"color:{color}")
        self.status_label.setText(text)
        self._feedback_timer.start(1800)

    def _clear_feedback(self) -> None:
        self.status_label.setText("")

    def _update_marked_button(self) -> None:
        """Mirror the Results toolbar's Marked files count and enabled state.

        A reviewer who marks a copy here is one action from removing it, and
        closing Compare to hunt for the toolbar button was that action.
        """
        marked = getattr(self.mw, "_marked_count", 0)
        self.marked_button.setEnabled(marked > 0)
        self.marked_button.set_label_text(f"Marked files {marked}" if marked else "Marked files")
        if marked:
            self.marked_button.setToolTip(
                f"Review {_count(marked, 'file')} marked for removal and choose Move or Delete (M)"
            )
            self.marked_button.setAccessibleName(f"Marked files, {_count(marked, 'file')}")
        else:
            self.marked_button.setToolTip("No files are marked for removal yet")
            self.marked_button.setAccessibleName("Marked files")

    def _open_marked_files(self) -> None:
        """Close Compare and open the Actions dialog for the marked files."""
        if getattr(self.mw, "_marked_count", 0) <= 0:
            return
        self.done(0)
        QTimer.singleShot(0, self.mw._show_actions_dialog)

    def _hide(self, reason: str) -> None:
        """Hide the current pair for a named reason and show the next one."""
        if not self.pairs or self._stale():
            return
        mw = self.mw
        c = self.pairs[self.index]
        key_a, key_b, content = mw._write_dismissal(c, reason)
        self._remember(
            {
                "kind": "hide",
                "pair": c,
                "index": self.index,
                "key_a": key_a,
                "key_b": key_b,
                "content": content,
            }
        )
        with contextlib.suppress(ValueError):
            mw.all_pairs.remove(c)
        self.pairs.pop(self.index)
        self.dirty = True
        self._show()
        if self.pairs:
            # The next pair slides into this slot, so a number here would
            # describe a pair the reviewer is no longer looking at.
            self._announce(f"✓ Hidden · {_dismiss_reason_text(reason)}", tone="success")

    @override
    def done(self, result: int) -> None:
        # Release cards on every close — even a browse-only session
        # leaves live wrappers in mw.cards otherwise
        self._release_cards()
        super().done(result)
        if self.dirty:
            self.mw.reload_data()
