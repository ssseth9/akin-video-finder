"""Theme and contrast switch in place without a process restart."""

import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from PySide6.QtWidgets import (  # noqa: E402
    QApplication,  # noqa: E402
)

import akin_video_finder.gui.app as gui_app  # noqa: E402
from akin_video_finder.configuration.models import (  # noqa: E402
    AppearanceConfig,
    Config,
    RootConfig,
)
from akin_video_finder.gui import (
    main_window,  # noqa: E402
    startup,  # noqa: E402
)
from akin_video_finder.gui.theme import token  # noqa: E402
from akin_video_finder.persistence.repository import DatabaseRepository  # noqa: E402


@pytest.fixture()
def qapp():
    return QApplication.instance() or QApplication([])


def test_theme_change_rebuilds_in_place_and_keeps_view_state(tmp_path, qapp):
    cfg = Config(
        roots=[RootConfig(path=str(tmp_path))],
        appearance=AppearanceConfig(theme="light"),
    )
    cfg = replace(
        cfg,
        reporting=replace(cfg.reporting, output_directory=str(tmp_path / "reports")),
    )
    repo = DatabaseRepository(tmp_path / "v.db")
    old = gui_app.MainWindow(cfg, repo, tmp_path / "config.toml", defer_review=True)
    old.show()
    qapp.processEvents()

    old.tabs.setCurrentIndex(3)
    old._result_sort = "savings"
    old._result_hide_decided = True
    old._result_path_filter = "holiday"
    old._result_min_match = 20
    old._result_max_match = 95
    old._result_compact = True
    old._result_render_limit = 100
    old._scan_log_records = []
    state = old._appearance_state()

    dark = replace(cfg, appearance=AppearanceConfig(theme="dark"))
    old._apply_new_appearance(dark, False)
    qapp.processEvents()

    replacement = main_window._ACTIVE_WINDOW
    assert replacement is not None
    assert replacement is not old
    assert replacement.isVisible()
    assert replacement.config.appearance.theme == "dark"
    assert token("page") == "#2d2d2d"
    assert replacement.tabs.currentIndex() == 3
    assert replacement._result_sort == state["sort"] == "savings"
    assert replacement._result_hide_decided is True
    assert replacement._result_path_filter == "holiday"
    assert replacement._result_min_match == 20
    assert replacement._result_max_match == 95
    assert replacement._result_compact is True
    assert replacement._result_render_limit == 100

    replacement._sheet_sweep.stop()
    replacement._sheet_sweep_idle.stop()
    replacement.sheet_loader.watchdog.stop()
    replacement.close()
    replacement.deleteLater()
    main_window._ACTIVE_WINDOW = None
    startup._apply_appearance(qapp, cfg)
    repo.close()
