"""The Tools page reads as parallel actions in a grid.

The buttons used to be as wide as their labels and pinned to the top of their
cards: "Export report…" was the widest, "Clean up records…" the narrowest, and
the row of mixed widths read as a hierarchy the page does not have. The six
cards now share equal columns and put their action under the description, so
a wide window shows two rows instead of one tall column.
"""

import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from PySide6.QtWidgets import (  # noqa: E402  # noqa: E402
    QApplication,
    QLabel,
    QPushButton,
    QScrollArea,
)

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
    win.show()
    qapp.processEvents()
    yield win
    win._sheet_sweep.stop()
    win._sheet_sweep_idle.stop()
    win.sheet_loader.watchdog.stop()
    win.close()
    win.deleteLater()
    repo.close()


def _buttons(win) -> list[QPushButton]:
    return win.settings_tab.findChildren(QPushButton)


def test_the_tools_page_scrolls_instead_of_claiming_the_window_height(window):
    """Regression: the six cards made Tools taller than a short window.

    The page was a plain widget, so its content minimum propagated to the
    window and pushed the global Pause/Stop strip down under the taskbar.
    A scroll area bounds that minimum; the bottom strip keeps its place.
    """
    scroll = window.settings_tab.findChild(QScrollArea)

    assert scroll is not None
    assert scroll.widgetResizable()
    assert window.settings_tab.minimumSizeHint().height() < 100


def test_the_tools_actions_are_inside_the_scroll_page(window):
    scroll = window.settings_tab.findChild(QScrollArea)
    page_buttons = set(scroll.widget().findChildren(QPushButton))

    assert set(_buttons(window)) == page_buttons


def test_the_actions_read_as_short_parallel_verbs(window):
    assert [button.text() for button in _buttons(window)] == [
        "Manage…",
        "Export report…",
        "Review matches…",
        "Edit…",
        "Clear…",
        "Edit…",
        "Clean up…",
    ]


def test_the_action_buttons_share_one_width(window):
    widths = {button.width() for button in _buttons(window)}

    assert len(widths) == 1


def test_the_cards_form_two_rows_on_a_wide_page(window, qapp):
    """Six cards in one column left most of the window empty and hid the last."""
    window.tabs.setCurrentWidget(window.settings_tab)
    window.resize(1536, 900)
    qapp.processEvents()

    grid = window._tools_grid
    assert grid.width() > 1200
    assert grid._cols == 3
    rows = [grid.grid.getItemPosition(i)[0] for i in range(7)]
    assert rows == [0, 0, 0, 1, 1, 1, 2]
    # Equal columns, not a ragged edge
    assert len({card.width() for card in grid._cards}) == 1


def test_the_cards_fall_back_to_fewer_columns_when_narrow(window):
    """A card may not squeeze its icon, text and button below a usable width."""
    grid = window._tools_grid
    grid.resize(900, 600)
    grid._relayout()
    assert grid._cols == 2

    grid.resize(600, 600)
    grid._relayout()
    assert grid._cols == 1


def test_the_buttons_sit_at_the_bottom_of_their_cards(window):
    for button in _buttons(window):
        card = button.parentWidget()
        assert button.geometry().bottom() <= card.rect().bottom()
        assert card.rect().bottom() - button.geometry().bottom() <= 24


def test_clear_memory_is_disabled_when_nothing_is_remembered(window, monkeypatch):
    button = window._tools_removed_capture["button"]
    assert button.isEnabled() is False

    monkeypatch.setattr(window.repository, "get_deleted_content_count", lambda: 2)
    window._update_tools_counts()

    assert button.isEnabled() is True


def test_appearance_card_does_not_repeat_the_same_list(window):
    descriptions = [
        label.text() for label in window.settings_tab.findChildren(QLabel) if label.text()
    ]
    assert any("Interface scale applies on the next start." in text for text in descriptions)
    assert not any(text.count("Theme, contrast, and reduced motion") > 1 for text in descriptions)
