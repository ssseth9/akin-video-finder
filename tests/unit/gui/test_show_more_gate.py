"""Show more appends only a fully rendered page.

The next page is warmed while the current page is reviewed. If the user asks
for it before that batch finishes, the current page stays usable and the
button says "Preparing previews…"; the new cards are not appended until every
sheet they will show is resolved. A card that still says "rendering…" is
never added.
"""

import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from PySide6.QtWidgets import (  # noqa: E402
    QApplication,  # noqa: E402
)

import akin_video_finder.gui.app as gui_app  # noqa: E402
from akin_video_finder.configuration.models import Config, RootConfig  # noqa: E402
from akin_video_finder.gui import (
    review_page,  # noqa: E402
)
from akin_video_finder.persistence.repository import DatabaseRepository  # noqa: E402


@pytest.fixture()
def qapp():
    return QApplication.instance() or QApplication([])


def _window(tmp_path, qapp, monkeypatch):
    monkeypatch.setattr(review_page, "RESULT_PAGE_SIZE", 2)
    cfg = Config(roots=[RootConfig(path=str(tmp_path))])
    cfg = replace(
        cfg,
        reporting=replace(cfg.reporting, output_directory=str(tmp_path / "reports")),
    )
    repo = DatabaseRepository(tmp_path / "v.db")
    scan_id = repo.create_scan("test")
    root_id = repo.get_or_create_root(str(tmp_path), str(tmp_path).lower())
    ids = []
    for i in range(8):
        video = tmp_path / f"v{i}.mp4"
        video.write_bytes(b"x")
        ids.append(
            repo.create_file(
                root_id,
                str(video),
                str(video).lower(),
                video.name,
                ".mp4",
                1,
                1000 + i,
                scan_id,
            )
        )
    for pair in range(4):
        repo.create_pair_comparison(
            scan_id,
            ids[pair * 2],
            ids[pair * 2 + 1],
            f"v{pair}",
            "VERY_LIKELY",
            1.0,
            0.01,
            12,
        )
    repo.commit()

    win = gui_app.MainWindow(cfg, repo, tmp_path / "config.toml")
    win.reload_data()
    return win, repo


def _close(win, repo) -> None:
    win._sheet_sweep.stop()
    win._sheet_sweep_idle.stop()
    win.sheet_loader.watchdog.stop()
    win.close()
    win.deleteLater()
    repo.close()


def test_show_more_waits_for_every_next_page_sheet(tmp_path, qapp, monkeypatch):
    win, repo = _window(tmp_path, qapp, monkeypatch)
    try:
        requested: list[int] = []
        monkeypatch.setattr(
            win.sheet_loader,
            "request",
            lambda row, duration, priority=0: requested.append(row["id"]),
        )
        win.sheet_loader.pending.clear()

        assert win._result_render_limit == 2
        win._show_more_pairs()

        # Nothing is appended yet, the current page remains, and the control
        # says what it is waiting for instead of showing "rendering…" cards.
        assert win._result_render_limit == 2
        assert len(win._pair_boxes) == 2
        assert win._page_gate_ids
        assert set(requested) == win._page_gate_ids
        assert win._show_more_button is not None
        assert win._show_more_button.text() == "Preparing previews…"
        assert not win._show_more_button.isEnabled()

        for fid in list(win._page_gate_ids):
            win._resolve_page_gate(fid)
        qapp.processEvents()

        assert win._result_render_limit == 4
        assert len(win._pair_boxes) == 4
        assert win._show_more_button is None
    finally:
        _close(win, repo)
