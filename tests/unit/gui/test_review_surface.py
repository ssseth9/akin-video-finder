"""The review surface: pair header, details, decision badges, empty states."""

import json
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from PySide6.QtCore import QSize, QSizeF, Qt  # noqa: E402
from PySide6.QtGui import (  # noqa: E402
    QColor,
    QFont,
    QImage,
    QPainter,
    QShortcut,  # noqa: E402
)
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402  # noqa: E402
    QApplication,
    QLabel,
    QPushButton,
    QWidget,
)

import akin_video_finder.gui.app as gui_app  # noqa: E402
import akin_video_finder.gui.widgets as gui_widgets  # noqa: E402
from akin_video_finder.application.actions import ActionService  # noqa: E402
from akin_video_finder.configuration.models import Config, RootConfig  # noqa: E402
from akin_video_finder.core.models import ProbeStatus  # noqa: E402
from akin_video_finder.gui import (
    cards,  # noqa: E402
    compare_dialog,  # noqa: E402
    dialogs,  # noqa: E402
    formatting,  # noqa: E402
    frame_overlay,  # noqa: E402
    sheet_loader,  # noqa: E402
)
from akin_video_finder.persistence.repository import (  # noqa: E402
    DISMISS_REASON_FALSE_POSITIVE,
    DISMISS_REASON_KEEP_DUPLICATES,
    DatabaseRepository,
)


@pytest.fixture()
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def review(tmp_path, qapp, monkeypatch):
    """One POSSIBLE pair with evidence and real probe metrics."""
    monkeypatch.setattr(sheet_loader, "generate_contact_sheet", lambda *a, **k: False)
    cfg = Config(roots=[RootConfig(path=str(tmp_path))])
    repo = DatabaseRepository(tmp_path / "v.db")
    scan_id = repo.create_scan("test")
    root_id = repo.get_or_create_root(str(tmp_path), str(tmp_path).lower())
    ids = []
    for i, (size, duration) in enumerate(((1_000_000, 6873.42), (2_000_000, 6873.61))):
        video = tmp_path / f"v{i}.mp4"
        video.write_bytes(b"x" * size)
        file_id = repo.create_file(
            root_id,
            str(video),
            str(video).lower(),
            video.name,
            ".mp4",
            size,
            1000 + i,
            scan_id,
        )
        repo.create_probe_metadata(
            file_id,
            ProbeStatus.SUCCESS,
            "v1",
            container_duration=duration,
            container_bitrate=5_000_000,
            primary_video_codec="h264",
            primary_video_width=1920,
            primary_video_height=1080,
        )
        ids.append(file_id)
    evidence = json.dumps(
        {
            "mode": "trim-offset-trim",
            "matching_frames": 38,
            "frames_compared": 48,
            "coverage_a": 1.0,
            "coverage_b": 1.0,
            "offset_seconds": 12.0,
            "audio_distance": 0.004,
        }
    )
    repo.create_pair_comparison(
        scan_id,
        ids[0],
        ids[1],
        "v1",
        "POSSIBLE",
        0.79,
        0.105,
        48,
        evidence=evidence,
    )
    repo.commit()
    win = gui_app.MainWindow(cfg, repo, tmp_path / "config.toml")
    win.reload_data()
    yield win, repo, ids
    win._sheet_sweep.stop()
    win._sheet_sweep_idle.stop()
    win.sheet_loader.watchdog.stop()
    win.close()
    win.deleteLater()
    repo.close()


def _labels(widget) -> list[str]:
    return [
        label.full_text() if isinstance(label, cards.ElidedLabel) else label.text()
        for label in widget.findChildren(QLabel)
    ]


def test_pair_header_says_the_sentence_and_hides_raw_diagnostics(review) -> None:
    win, _repo, _ids = review
    texts = _labels(win._result_container)
    assert "Pair 1 of 1" in texts
    assert "Possible duplicate" in texts
    assert "79.00% frame match" in texts
    assert any(t == "38 of 48 sampled frames matched · trimmed copy · audio similar" for t in texts)
    assert not any("dist 0.105" in t or "mode=" in t for t in texts)


def test_compare_pairs_is_the_primary_action(review) -> None:
    win, _repo, _ids = review
    assert win._compare_button.text() == "Compare pairs"
    assert win._compare_button.property("role") == "primary"


def test_the_details_dialog_keeps_the_raw_values(review) -> None:
    win, _repo, _ids = review
    dialog = dialogs.PairDetailsDialog(win, win.all_pairs[0])
    dialog.show()
    QApplication.processEvents()
    texts = " ".join(_labels(dialog))
    assert "trim-offset-trim" in texts
    assert "38 of 48" in texts
    assert "+12.000 s" in texts
    assert "0.0040" in texts
    # The exact values behind the chips: bytes, raw seconds, bps, codec.
    assert "1,000,000 bytes" in texts
    assert "6873.42 s" in texts
    assert "1920 × 1080" in texts
    assert "5,000,000 bps" in texts
    assert "H.264" in texts
    assert dialog.height() < 520
    dialog.close()
    dialog.deleteLater()


def test_file_card_path_is_clickable_and_has_no_show_in_folder_link(review) -> None:
    win, _repo, ids = review
    card = win.cards[ids[0]][0]
    assert card.name_label.text() == "v0.mp4"
    assert "v0.mp4" not in card.folder_label.text()
    assert card.name_label.cursor().shape() == Qt.CursorShape.PointingHandCursor
    assert card.folder_label.cursor().shape() == Qt.CursorShape.PointingHandCursor
    button_texts = [b.text() for b in card.findChildren(QPushButton)]
    assert "Show in folder" not in button_texts
    assert "Open in player" not in button_texts
    assert card.image_label.play_button.toolTip() == "Open in player"


def test_only_the_best_metric_chip_is_marked(review) -> None:
    win, _repo, ids = review
    cards = [win.cards[ids[0]][0], win.cards[ids[1]][0]]
    chip_texts = [t for card in cards for t in _labels(card) if "▲" in t]
    assert chip_texts
    assert not any("GB" in text and "▲" in text for text in chip_texts)


def test_a_decision_replaces_only_its_own_recommendation_badge(review) -> None:
    win, _repo, ids = review
    cards = [win.cards[ids[0]][0], win.cards[ids[1]][0]]
    candidate = next(card for card in cards if card.recommend_remove)
    keeper = next(card for card in cards if not card.recommend_remove)
    assert candidate.recommendation_badge.text() == "★ Recommended to remove"
    assert keeper.recommendation_badge.text() == ""

    candidate._decide("remove")
    assert candidate.remove_badge.text() == "Remove"
    assert candidate.recommendation_badge.text() == ""
    assert keeper.remove_badge.text() == ""
    assert not keeper.remove_button.isChecked()
    assert keeper.recommendation_badge.text() == ""

    candidate._decide(None)
    assert candidate.recommendation_badge.text() == "★ Recommended to remove"


def test_the_pair_header_offers_both_hide_reasons(review) -> None:
    """Two one-click reasons under one scope label.

    The old Ignore action hid both "not a duplicate" and "keep both" while
    recording only the first, so the reason now travels with the click.
    """
    win, repo, _ids = review
    box = win._pair_boxes[0]
    texts = [label.text() for label in box.findChildren(QLabel)]
    assert "Hide from all scans:" in texts
    buttons = {button.text(): button for button in box.findChildren(QPushButton)}
    assert "Ignore pair" not in buttons
    for text in ("Keep duplicates", "False positive"):
        assert buttons[text].property("role") == "secondary"
        assert buttons[text].findChildren(QLabel) == []

    buttons["Keep duplicates"].click()

    stored = repo.get_dismissed_items()
    assert len(stored) == 1
    assert stored[0]["reason"] == DISMISS_REASON_KEEP_DUPLICATES
    assert win.all_pairs == []


def test_the_progress_reading_follows_a_decision(review) -> None:
    win, _repo, ids = review
    assert win._review_progress_label.text() == "0 of 1 reviewed"
    win.cards[ids[0]][0]._decide("keep")
    assert win._review_progress_label.text() == "1 of 1 reviewed"
    assert win._review_progress.value() == 100


def test_hiding_a_pair_offers_undo_and_undo_restores_it(review) -> None:
    win, repo, _ids = review
    comparison = win.all_pairs[0]
    box = win._pair_boxes[0]
    assert win._review_toast.isHidden()

    win._dismiss_pair(comparison, box, reason=DISMISS_REASON_FALSE_POSITIVE)

    assert win.all_pairs == []
    assert win._review_toast._message.text() == "Match hidden · False positive"
    assert not win._review_toast.isHidden()
    assert repo.get_dismissed_items()[0]["reason"] == DISMISS_REASON_FALSE_POSITIVE

    undo = next(
        button for button in win._review_toast.findChildren(QPushButton) if button.text() == "Undo"
    )
    undo.click()

    assert len(win.all_pairs) == 1
    assert repo.get_dismissed_pairs() == set()
    assert win._review_progress_label.text() == "0 of 1 reviewed"


def test_the_results_page_binds_undo_but_not_ignore(review) -> None:
    win, _repo, _ids = review
    keys = {shortcut.key().toString() for shortcut in win._result_container.findChildren(QShortcut)}
    assert "U" in keys
    assert "I" not in keys


def test_a_certain_match_turns_the_whole_confidence_marker_green(review) -> None:
    win, _repo, _ids = review
    win.all_pairs[0]["match_fraction"] = 1.0
    win._rebuild_review_tabs()
    box = win._pair_boxes[0]
    confidence = formatting._match_color(1.0, win.config.matching.possible_threshold)
    pill = box.findChild(QLabel, "confidencePill")
    dot = box.findChild(QLabel, "confidenceDot")
    halo = box.findChild(QLabel, "confidenceDotHalo")
    assert pill is not None and dot is not None and halo is not None
    assert confidence in pill.styleSheet()
    assert confidence in dot.styleSheet()
    assert formatting._with_alpha(confidence, 0.13) in halo.styleSheet()


def test_pair_details_names_the_classification_in_badge_words(review) -> None:
    """The enum leaked into the one human-facing row in that dialog."""
    win, _repo, ids = review
    comparison = dict(win.all_pairs[0])
    comparison["classification"] = "VERY_LIKELY"

    dialog = dialogs.PairDetailsDialog(win, comparison)
    try:
        texts = [label.text() for label in dialog.findChildren(QLabel)]
        assert "Very likely duplicate" in texts
        assert "VERY_LIKELY" not in texts
    finally:
        dialog.close()
        dialog.deleteLater()


def test_strictness_midpoint_is_the_untouched_default() -> None:
    """Visiting the slider and returning to 50% used to rewrite thresholds.

    The linear map's midpoint was 0.105 / 0.085 / 7 frames where the
    MatchingConfig defaults are 0.10 / 0.08 / 6, so a scan run after a
    glance at the slider used different matching values than the first run.
    """
    from akin_video_finder.configuration.models import MatchingConfig

    defaults = MatchingConfig()
    fields = formatting._strictness_fields(50)
    for key, value in fields.items():
        assert value == getattr(defaults, key), key
    # The measured ends are untouched
    assert fields["frame_match_max_distance"] == 0.1
    assert formatting._strictness_fields(0)["frame_match_max_distance"] == 0.15
    assert formatting._strictness_fields(100)["frame_match_max_distance"] == 0.06


def test_removing_copies_does_not_auto_keep_the_shared_copy(review, tmp_path) -> None:
    """Explicit only: removing two peers leaves the shared copy untouched."""
    win, repo, ids = review
    root_id = repo.get_all_roots()[0]["id"]
    video = tmp_path / "v2.mp4"
    video.write_bytes(b"x")
    third = repo.create_file(
        root_id, str(video), str(video).lower(), video.name, ".mp4", 1, 1002, win.scan_id
    )
    repo.create_pair_comparison(win.scan_id, ids[0], third, "v1", "VERY_LIKELY", 1.0, 0.01, 12)
    repo.commit()
    win.reload_data()

    win.cards[ids[1]][0]._decide("remove")
    card = next(c for c in win.cards[third] if ids[0] in c.peer_ids)
    card._decide("remove")

    assert not win.decisions.get(ids[0])
    assert win.decisions[ids[1]] == "remove"
    assert win.decisions[third] == "remove"
    assert win.fully_removed_sets() == []


def test_legacy_all_removed_set_is_called_out_in_actions(review, tmp_path, monkeypatch) -> None:
    """Decisions written before the invariant are still guarded."""
    win, repo, ids = review
    repo.set_decision(win.scan_id, ids[0], "remove")
    repo.set_decision(win.scan_id, ids[1], "remove")
    repo.commit()
    win.reload_data()
    assert win.fully_removed_sets()
    # The fixture's inventory mtime is synthetic, so the real plan would skip
    # both files as changed; the banner is what this test is about
    plan = SimpleNamespace(
        removals=[
            SimpleNamespace(path=str(tmp_path / "v0.mp4"), size=1_000_000),
            SimpleNamespace(path=str(tmp_path / "v1.mp4"), size=2_000_000),
        ],
        total_bytes=3_000_000,
        skipped=[],
    )
    monkeypatch.setattr(ActionService, "plan_removals", lambda self, scan_id: plan)

    dialog = dialogs.ActionsDialog(win)
    try:
        texts = " ".join(_labels(dialog))
        assert "every copy of 1 video" in texts
        assert "nothing would be left" in texts
    finally:
        dialog.close()
        dialog.deleteLater()


def test_undoing_the_removal_clears_the_auto_keep(review) -> None:
    win, _repo, ids = review
    card = win.cards[ids[1]][0]
    card._decide("remove")
    card._decide(None)
    assert not win.decisions.get(ids[1])
    assert not win.decisions.get(ids[0])


def test_a_legacy_keep_decision_still_reads_as_kept(review) -> None:
    """Rows written before the pair-level split keep their meaning."""
    win, repo, ids = review
    repo.set_decision(win.scan_id, ids[0], "keep")
    repo.commit()
    win.reload_data()

    card = win.cards[ids[0]][0]
    assert win.decisions[ids[0]] == "keep"
    assert card.kept_badge.text() == "✓ Kept"
    assert not hasattr(card, "keep_button")


def test_a_second_click_on_remove_undoes_the_decision(review) -> None:
    win, _repo, ids = review
    card = win.cards[ids[1]][0]
    card.remove_button.click()
    assert win.decisions[ids[1]] == "remove"
    card.remove_button.click()
    assert not win.decisions.get(ids[1])
    assert not win.decisions.get(ids[0])


def test_the_mark_button_is_bold_and_compare_shows_its_key(review) -> None:
    """The action must not read as an empty bar, and its key sits on the face."""
    win, _repo, ids = review
    card = win.cards[ids[0]][0]
    assert "font-weight:600" in card.remove_button.styleSheet()

    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    try:
        left, right = dialog._dialog_cards
        left_faces = [label.text() for label in left.remove_button.findChildren(QLabel)]
        assert "Mark for removal" in left_faces
        assert "F" in left_faces
        right_faces = [label.text() for label in right.remove_button.findChildren(QLabel)]
        assert "G" in right_faces
        assert left.remove_button.accessibleName().startswith("Mark ")

        # Each copy carries its own key, always
        left_cap = next(w for w in left.remove_button.findChildren(gui_widgets.Keycap))
        right_cap = next(w for w in right.remove_button.findChildren(gui_widgets.Keycap))
        assert not left_cap.isHidden()
        assert not right_cap.isHidden()

        # Every other Compare button keeps the app's regular label weight
        for button in (
            dialog.marked_button,
            dialog.close_button,
            dialog.prev_button,
            dialog.next_button,
            dialog.undo_button,
            dialog.keep_duplicates_button,
            dialog.false_positive_button,
        ):
            assert button._label.font().weight() == QFont.Weight.Normal
        mark_label = next(
            label
            for label in left.remove_button.findChildren(QLabel)
            if label.text() == "Mark for removal"
        )
        assert mark_label.font().weight() == QFont.Weight.DemiBold
    finally:
        dialog.close()
        dialog.deleteLater()


def test_marked_buttons_say_undo_mark(review) -> None:
    win, _repo, ids = review
    card = win.cards[ids[0]][0]
    card._decide("remove")
    assert card.remove_button.text() == "Undo mark"
    assert card.remove_button.accessibleName() == "Undo removal mark for v0.mp4"
    card._decide(None)
    assert card.remove_button.text() == "Mark for removal"

    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    try:
        left, _right = dialog._dialog_cards
        dialog._remove_side(0)
        assert "Undo mark" in [label.text() for label in left.remove_button.findChildren(QLabel)]
        assert left.remove_button.accessibleName().startswith("Undo removal mark for")
        dialog._remove_side(0)
        assert "Mark for removal" in [
            label.text() for label in left.remove_button.findChildren(QLabel)
        ]
    finally:
        dialog.close()
        dialog.deleteLater()


def test_compare_uses_one_key_per_copy(review) -> None:
    """F and G name their copy, so neither depends on where focus sits."""
    win, _repo, _ids = review
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    try:
        left, right = dialog._dialog_cards
        left_cap = next(w for w in left.remove_button.findChildren(gui_widgets.Keycap))
        right_cap = next(w for w in right.remove_button.findChildren(gui_widgets.Keycap))
        assert left_cap.text() == "F"
        assert right_cap.text() == "G"

        dialog._remove_side(0)
        assert win.decisions.get(dialog._file_ids[0]) == "remove"
        assert not win.decisions.get(dialog._file_ids[1])
        assert dialog.index == 0
        assert "Marked left copy" in dialog.status_label.text()
        assert dialog.marked_button.isEnabled()

        dialog._remove_side(0)
        assert not win.decisions.get(dialog._file_ids[0])
        assert "Mark removed" in dialog.status_label.text()
        assert "left copy" in dialog.status_label.text()
        assert not dialog.marked_button.isEnabled()

        # C restores the mark the second press cleared.
        dialog._undo_last()
        assert win.decisions.get(dialog._file_ids[0]) == "remove"
        dialog._undo_last()

        dialog._remove_side(1)
        assert not win.decisions.get(dialog._file_ids[0])
        assert win.decisions.get(dialog._file_ids[1]) == "remove"
        assert dialog.index == 0
        assert "Marked right copy" in dialog.status_label.text()

        dialog._remove_side(1)
        assert not win.decisions.get(dialog._file_ids[1])
        assert "Mark removed" in dialog.status_label.text()
        assert "right copy" in dialog.status_label.text()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_the_card_has_no_undo_button(review) -> None:
    win, _repo, ids = review
    card = win.cards[ids[0]][0]
    button_texts = [b.text() for b in card.findChildren(QPushButton)]
    assert "Undo decision" not in button_texts


def test_a_double_click_on_remove_does_not_cancel_the_decision(review) -> None:
    """The second press of a double-click is not a second click.

    It reached the button as another ``clicked``, and the card's own
    "second click undoes" rule cancelled the decision the reviewer had just
    made — a double-click on Mark for removal left the file untouched.
    """
    win, _repo, ids = review
    card = win.cards[ids[0]][0]

    # A real double-click is click + dblclick; QTest.mouseDClick sends only
    # the dblclick half, so both are needed to describe the bug
    QTest.mouseClick(card.remove_button, Qt.MouseButton.LeftButton)
    assert win.decisions[ids[0]] == "remove"
    QTest.mouseDClick(card.remove_button, Qt.MouseButton.LeftButton)

    assert win.decisions[ids[0]] == "remove"
    assert card.remove_button.isChecked()


def test_compare_replaces_ignore_with_both_hide_reasons(review) -> None:
    win, _repo, _ids = review
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    try:
        keys = {shortcut.key().toString() for shortcut in dialog.findChildren(QShortcut)}
        assert {"1", "2", "F", "G", "M", "C"} <= keys
        assert "I" not in keys
        shortcuts = {
            shortcut.key().toString(): shortcut for shortcut in dialog.findChildren(QShortcut)
        }
        assert not shortcuts["F"].autoRepeat()
        assert not shortcuts["G"].autoRepeat()
        assert dialog.keep_duplicates_button.accessibleName().startswith("Keep duplicates")
        assert dialog.false_positive_button.accessibleName().startswith("False positive")
    finally:
        dialog.close()
        dialog.deleteLater()


def test_compare_marked_files_follows_the_marks(review) -> None:
    """The route to removal is visible exactly while there is something to act on."""
    win, _repo, _ids = review
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    try:
        assert not dialog.marked_button.isEnabled()

        dialog._remove_side(0)

        assert dialog.marked_button.isEnabled()
        assert "1 file" in dialog.marked_button.accessibleName()

        dialog._undo_last()
        assert not dialog.marked_button.isEnabled()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_compare_marked_files_opens_the_actions_dialog(review, qapp) -> None:
    win, _repo, _ids = review
    opened: list[bool] = []
    win._show_actions_dialog = lambda: opened.append(True)
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    try:
        dialog._remove_side(0)

        dialog._open_marked_files()
        assert dialog.isHidden()
        qapp.processEvents()

        assert opened == [True]
    finally:
        dialog.close()
        dialog.deleteLater()


def test_compare_g_marks_the_right_copy(review) -> None:
    win, _repo, ids = review
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    try:
        dialog._remove_side(1)

        assert win.decisions[dialog._file_ids[1]] == "remove"
        assert not win.decisions.get(dialog._file_ids[0])
        assert dialog._file_ids[1] in ids
    finally:
        dialog.close()
        dialog.deleteLater()


def test_compare_keys_toggle_from_the_keyboard(review, qapp) -> None:
    win, _repo, _ids = review
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    try:
        dialog.show()
        qapp.processEvents()
        left_id, right_id = dialog._file_ids

        QTest.keyClick(dialog, Qt.Key.Key_F)
        assert win.decisions.get(left_id) == "remove"
        QTest.keyClick(dialog, Qt.Key.Key_F)
        assert not win.decisions.get(left_id)

        QTest.keyClick(dialog, Qt.Key.Key_G)
        assert win.decisions.get(right_id) == "remove"
        QTest.keyClick(dialog, Qt.Key.Key_G)
        assert not win.decisions.get(right_id)
    finally:
        dialog.close()
        dialog.deleteLater()


def test_compare_undo_takes_back_a_card_button_mark(review) -> None:
    """C works the same whether the mark came from F/G or the card's button."""
    win, _repo, _ids = review
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    try:
        fid = dialog._file_ids[0]
        dialog._dialog_cards[0].remove_button.click()

        assert win.decisions.get(fid) == "remove"
        assert dialog.status_label.text() == "✓ Marked left copy for removal"

        dialog._undo_last()

        assert not win.decisions.get(fid)
        assert dialog.status_label.text().startswith("Undid mark")
    finally:
        dialog.close()
        dialog.deleteLater()


def test_compare_undo_with_nothing_to_undo_says_so(review) -> None:
    win, _repo, _ids = review
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    try:
        dialog._undo_last()
        assert dialog.status_label.text() == "Nothing to undo"
    finally:
        dialog.close()
        dialog.deleteLater()


def test_compare_navigation_says_which_pair_is_on_screen(review) -> None:
    """Identical neighbours make a successful → look like a missed click."""
    win, _repo, _ids = review
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    try:
        dialog._move(1)
        assert dialog.status_label.text() == "Pair 1 of 1"
    finally:
        dialog.close()
        dialog.deleteLater()


def test_compare_evidence_strip_names_itself(review) -> None:
    win, _repo, _ids = review
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    try:
        assert dialog.evidence_title.text() == "Why this pair"
        assert "38 of 48 sampled frames matched" in dialog.evidence_label.text()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_compare_empty_state_reports_the_run(review) -> None:
    win, _repo, _ids = review
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    dialog._hide(DISMISS_REASON_KEEP_DUPLICATES)
    assert dialog._stack.currentWidget() is dialog._empty
    body = dialog._empty.body_label.text()
    assert "1 pair checked" in body
    assert "Hidden matches stay out of this scan and future scans" in body
    buttons = [b.text() for b in dialog._empty.findChildren(QPushButton)]
    assert "Review hidden matches" in buttons
    assert "Go to Scan" in buttons
    assert "Scan again" not in buttons
    first = dialog._empty.actions_layout.itemAt(0).widget()
    second = dialog._empty.actions_layout.itemAt(1).widget()
    assert first.text() == "Go to Scan"
    assert first.property("role") == "primary"
    assert second.text() == "Review hidden matches"


def test_compare_empty_state_returns_to_scan(review, qapp) -> None:
    win, _repo, _ids = review
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    dialog._hide(DISMISS_REASON_KEEP_DUPLICATES)
    win.tabs.setCurrentWidget(win._result_container)
    button = next(b for b in dialog._empty.findChildren(QPushButton) if b.text() == "Go to Scan")

    button.click()
    qapp.processEvents()
    qapp.processEvents()

    assert dialog.isHidden()
    assert win.tabs.currentWidget() is win._scan_tab


def test_compare_opens_window_modal_so_the_frame_overlay_can_take_focus(
    review, monkeypatch
) -> None:
    win, _repo, _ids = review
    seen: list[Qt.WindowModality] = []

    def fake_exec(dialog):
        seen.append(dialog.windowModality())
        return 0

    monkeypatch.setattr(compare_dialog.CompareDialog, "exec", fake_exec)
    win._show_compare()

    assert seen == [Qt.WindowModality.WindowModal]


def test_a_compare_card_frame_opens_the_overlay_over_the_main_window(review, monkeypatch) -> None:
    win, _repo, _ids = review
    monkeypatch.setattr(frame_overlay, "extract_frame_png", lambda *args, **kwargs: b"")
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    dialog.show()
    QApplication.processEvents()
    try:
        dialog._dialog_cards[0].frame_requested.emit(1.0)
        QApplication.processEvents()
        overlay = next(o for o in frame_overlay._FRAME_OVERLAYS if o.isVisible() and o._host is win)
        assert overlay._cover is dialog
        overlay.close()
        QApplication.processEvents()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_compare_dialog_blurs_the_page_behind_it(review) -> None:
    win, _repo, _ids = review
    win.show()
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    try:
        dialog.show()
        assert dialog._backdrop is not None
        assert dialog._backdrop.isVisible()
        assert dialog._backdrop._pixmap is not None
        assert not dialog._backdrop._pixmap.isNull()
    finally:
        dialog.close()
        dialog.deleteLater()
    assert not dialog._backdrop.isVisible()


def test_backdrop_fills_the_device_area_not_the_logical_rect(qapp) -> None:
    """A scaled display paints into a device-sized store while the painter's
    transform stays unscaled; the snapshot must span the store, not its
    logical rect — else it covers a corner of the page."""
    window = QWidget()
    window.resize(80, 60)
    window.setStyleSheet("background: #ffffff;")
    window.show()
    backdrop = gui_widgets.BackdropBlur(window)
    backdrop.refresh()
    try:
        device = QSize(400, 300)
        canvas = QImage(device, QImage.Format.Format_RGB32)
        canvas.fill(QColor(0, 0, 0))
        painter = QPainter(canvas)
        backdrop._paint(painter, QSizeF(device))
        painter.end()
        for x, y in (
            (5, 5),
            (device.width() - 5, 5),
            (5, device.height() - 5),
            (device.width() - 5, device.height() - 5),
        ):
            assert canvas.pixelColor(x, y).red() > 40
    finally:
        backdrop.hide()
        window.close()


def test_remove_only_touches_the_clicked_file(review) -> None:
    win, _repo, ids = review
    win.cards[ids[1]][0]._decide("remove")

    assert win.decisions[ids[1]] == "remove"
    assert not win.decisions.get(ids[0])
    assert win.cards[ids[0]][0].remove_badge.text() == ""


def test_both_legacy_keeps_still_render(review) -> None:
    """A scan reviewed before the split can carry two kept files."""
    win, repo, ids = review
    repo.set_decision(win.scan_id, ids[0], "keep")
    repo.set_decision(win.scan_id, ids[1], "keep")
    repo.commit()
    win.reload_data()

    assert win.decisions[ids[0]] == "keep"
    assert win.decisions[ids[1]] == "keep"
    assert win.cards[ids[0]][0].kept_badge.text() == "\u2713 Kept"
    assert win.cards[ids[1]][0].kept_badge.text() == "\u2713 Kept"


def test_a_loaded_legacy_keep_stays_half_decided(review) -> None:
    win, repo, ids = review
    repo.set_decision(win.scan_id, ids[0], "keep")
    repo.commit()

    win.reload_data()

    assert win.decisions[ids[0]] == "keep"
    assert not win.decisions.get(ids[1])
    assert win.cards[ids[1]][0].remove_button.isChecked() is False


def test_compare_hides_the_pair_with_the_chosen_reason(review) -> None:
    win, repo, _ids = review
    dialog = compare_dialog.CompareDialog(win, start_pair=win.all_pairs[0])
    try:
        dialog._hide(DISMISS_REASON_FALSE_POSITIVE)

        stored = repo.get_dismissed_items()
        assert len(stored) == 1
        assert stored[0]["reason"] == DISMISS_REASON_FALSE_POSITIVE
        assert win.all_pairs == []
        assert dialog._stack.currentWidget() is dialog._empty
    finally:
        dialog.close()
        dialog.deleteLater()


def test_undo_clears_only_the_clicked_file(review) -> None:
    win, _repo, ids = review
    win.cards[ids[0]][0]._decide("remove")
    win.cards[ids[1]][0]._decide("remove")
    win.cards[ids[1]][0]._decide(None)

    assert win.decisions[ids[0]] == "remove"
    assert not win.decisions.get(ids[1])


def test_marking_both_sides_for_removal_is_flagged(review) -> None:
    win, _repo, ids = review
    win.cards[ids[0]][0]._decide("remove")
    win.cards[ids[1]][0]._decide("remove")

    assert win.decisions[ids[0]] == "remove"
    assert win.decisions[ids[1]] == "remove"
    assert win.fully_removed_sets()
