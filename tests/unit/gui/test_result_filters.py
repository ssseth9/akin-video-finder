"""Result filters are a view over existing pairs, not a new scan."""

import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

import akin_video_finder.gui.app as gui_app  # noqa: E402
from akin_video_finder.configuration.models import Config, RootConfig  # noqa: E402
from akin_video_finder.persistence.repository import DatabaseRepository  # noqa: E402


@pytest.fixture()
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def window(tmp_path, qapp):
    cfg = Config(roots=[RootConfig(path=str(tmp_path))])
    cfg = replace(cfg, reporting=replace(cfg.reporting, output_directory=str(tmp_path / "reports")))
    repo = DatabaseRepository(tmp_path / "v.db")
    win = gui_app.MainWindow(cfg, repo, tmp_path / "config.toml")
    win.reload_data()
    win.files = {
        1: {
            "id": 1,
            "original_path": "C:/keep/a.mp4",
            "normalized_path_key": "c:/keep/a.mp4",
            "size": 100,
        },
        2: {
            "id": 2,
            "original_path": "C:/other/b.mp4",
            "normalized_path_key": "c:/other/b.mp4",
            "size": 200,
        },
        3: {
            "id": 3,
            "original_path": "C:/keep/c.mp4",
            "normalized_path_key": "c:/keep/c.mp4",
            "size": 300,
        },
        4: {
            "id": 4,
            "original_path": "C:/other/d.mp4",
            "normalized_path_key": "c:/other/d.mp4",
            "size": 400,
        },
    }
    win.all_pairs = [
        {"file_a_id": 1, "file_b_id": 2, "match_fraction": 0.95, "classification": "VERY_LIKELY"},
        {"file_a_id": 3, "file_b_id": 4, "match_fraction": 0.80, "classification": "POSSIBLE"},
    ]
    yield win
    win._sheet_sweep.stop()
    win._sheet_sweep_idle.stop()
    win.sheet_loader.watchdog.stop()
    win.close()
    win.deleteLater()
    repo.close()


def _relations(pairs) -> list[tuple[int, int]]:
    return [(pair["file_a_id"], pair["file_b_id"]) for pair in pairs]


def test_path_and_match_filters_combine(window):
    window._result_path_filter = "keep"
    window._result_min_match = 90
    window._result_max_match = 100

    assert _relations(window._shown_pairs()) == [(1, 2)]


def test_a_cleared_filter_shows_every_pair(window):
    window._result_path_filter = ""
    window._result_min_match = 0
    window._result_max_match = 100

    assert len(window._shown_pairs()) == 2


def test_removed_content_suppresses_a_returning_copy(window):
    window.content_keys = {1: "content-1", 2: "content-2"}
    window.deleted_content_keys = {"content-1"}

    assert window._pair_dismissed(
        {"file_a_id": 1, "file_b_id": 2, "match_fraction": 0.95}
    )
    assert not window._pair_dismissed(
        {"file_a_id": 3, "file_b_id": 4, "match_fraction": 0.80}
    )


def test_compact_mode_resizes_existing_cards_without_rebuilding(window, qapp):
    window._rebuild_review_tabs()
    cards_before = {fid: list(cards) for fid, cards in window.cards.items()}
    assert cards_before

    window._compact_box.setChecked(True)
    qapp.processEvents()

    assert window._result_compact is True
    assert {fid: list(cards) for fid, cards in window.cards.items()} == cards_before
    assert all(
        card.image_label._crop_top
        for cards in window.cards.values()
        for card in cards
    )
    assert all(
        card.image_label.height() < 200
        for cards in window.cards.values()
        for card in cards
    )
