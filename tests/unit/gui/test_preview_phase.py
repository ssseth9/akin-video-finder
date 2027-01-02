"""The scan renders the whole first Results page before it is opened.

Regression: the paged review left ``_prefetch_result_sheets`` reading
``self.cards`` after the deferred reload had cleared it, so scan completion
queued nothing and every first view showed "rendering…". A second regression
gated only the opening pair and warmed the rest in the background: opening
Results still showed unrendered cards inside the first fifty. These tests pin
the current sequencing: every sheet the first page will show is rendered
while the bottom progress panel shows the batch and Results is disabled; a
plain startup load renders nothing.
"""

import os
import time
from dataclasses import replace
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from PySide6.QtWidgets import (  # noqa: E402
    QApplication,  # noqa: E402
)

import akin_video_finder.gui.app as gui_app  # noqa: E402
from akin_video_finder.configuration.models import Config, RootConfig  # noqa: E402
from akin_video_finder.gui import (
    review_page,  # noqa: E402
    sheet_loader,  # noqa: E402
)
from akin_video_finder.persistence.repository import DatabaseRepository  # noqa: E402


@pytest.fixture()
def qapp():
    return QApplication.instance() or QApplication([])


def _make_window(tmp_path, monkeypatch, pair_count: int):
    calls: list[str] = []

    def fake_sheet(*args, **kwargs):
        # Slow enough that a worker cannot finish and pop its pending entry
        # before _on_scan_finished measures the queue — an instant stub
        # races the count and makes the gate assertion flaky
        time.sleep(0.2)
        calls.append(str(args[0]))
        return True

    monkeypatch.setattr(sheet_loader, "generate_contact_sheet", fake_sheet)

    cfg = Config(roots=[RootConfig(path=str(tmp_path))])
    cfg = replace(cfg, reporting=replace(cfg.reporting, output_directory=str(tmp_path / "reports")))
    repo = DatabaseRepository(tmp_path / "v.db")
    scan_id = repo.create_scan("test")
    root_id = repo.get_or_create_root(str(tmp_path), str(tmp_path).lower())
    ids = []
    for i in range(pair_count * 2):
        video = tmp_path / f"v{i}.mp4"
        video.write_bytes(b"x")
        ids.append(
            repo.create_file(
                root_id, str(video), str(video).lower(), video.name, ".mp4", 1, 1000 + i, scan_id
            )
        )
    for pair in range(pair_count):
        repo.create_pair_comparison(
            scan_id, ids[pair * 2], ids[pair * 2 + 1], f"v{pair}", "VERY_LIKELY", 1.0, 0.01, 12
        )
    repo.commit()

    win = gui_app.MainWindow(cfg, repo, tmp_path / "config.toml")
    win.reload_data()
    return win, repo, calls


def _close_window(win, repo) -> None:
    # Timers outlive the widget unless stopped explicitly — a 15 s watchdog
    # firing after teardown would signal into a deleted window
    win._sheet_sweep.stop()
    win._sheet_sweep_idle.stop()
    win.sheet_loader.watchdog.stop()
    win.close()
    win.deleteLater()
    repo.close()


@pytest.fixture()
def window(tmp_path, qapp, monkeypatch):
    """One VERY_LIKELY pair, with FFmpeg stubbed out."""
    win, repo, calls = _make_window(tmp_path, monkeypatch, 1)
    yield win, repo, calls
    _close_window(win, repo)


@pytest.fixture()
def window_many(tmp_path, qapp, monkeypatch):
    """Three pairs; a whole first page that must be complete before opening."""
    win, repo, calls = _make_window(tmp_path, monkeypatch, 3)
    yield win, repo, calls
    _close_window(win, repo)


def _drain(win, timeout: float = 20.0) -> None:
    """Process events until the preview queue reports empty."""
    app = QApplication.instance()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and win._preview_total:
        app.processEvents()
        time.sleep(0.02)


def _wait_idle(win, timeout: float = 20.0) -> None:
    app = QApplication.instance()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and win.sheet_loader.pending:
        app.processEvents()
        time.sleep(0.02)


class TestPreviewPhase:
    def test_scan_finished_renders_the_whole_first_page_before_results(self, window_many):
        win, _repo, _calls = window_many
        result_index = win.tabs.indexOf(win._result_container)
        win._on_scan_finished({"status": "completed"})

        # Every sheet the page will show is queued; Results cannot be opened
        # while a card would still say "rendering…".
        assert win._preview_total == 6
        assert win._rendering_previews is True
        assert win.tabs.isTabEnabled(result_index) is False
        assert win.tabs.currentWidget() is not win._result_container

        _drain(win)

        assert win._preview_total == 0
        assert win.tabs.isTabEnabled(result_index) is True
        assert win.tabs.currentWidget() is win._result_container

    def test_preview_rendering_keeps_the_open_scan_log_tab(self, window_many):
        win, _repo, _calls = window_many
        win.tabs.setCurrentWidget(win._log_tab)
        win._on_scan_finished({"status": "completed"})

        # Rendering previews must not pull the view away from the scan log;
        # the bottom panel already shows the progress.
        assert win._rendering_previews is True
        assert win.tabs.currentWidget() is win._log_tab

        _drain(win)

        assert win.tabs.currentWidget() is win._result_container

    def test_every_first_page_file_renders_before_the_page_opens(self, window_many):
        win, _repo, calls = window_many
        win._on_scan_finished({"status": "completed"})
        _drain(win)

        # All six files are resolved by the gate, not one opening pair; the
        # stubbed renderer writes no cache file, so a card may ask again
        assert {Path(path).name for path in calls} == {f"v{i}.mp4" for i in range(6)}

    def test_the_gate_is_one_page_not_the_library(self, window_many, monkeypatch):
        win, _repo, _calls = window_many
        monkeypatch.setattr(review_page, "RESULT_PAGE_SIZE", 2)
        win._prefetch_result_sheets()

        # Two pairs fit the page; all four files are queued for the gate
        assert len(win.sheet_loader.pending) == 4

    def test_the_gate_loads_probes_for_durations(self, window_many):
        win, _repo, _calls = window_many
        win.probes = {}
        win._prefetch_result_sheets()

        for comparison in win.all_pairs:
            assert comparison["file_a_id"] in win.probes
            assert comparison["file_b_id"] in win.probes

    def test_stopping_the_gate_opens_results(self, window_many):
        win, _repo, _calls = window_many
        win._on_scan_finished({"status": "completed"})
        assert win._rendering_previews is True

        win._on_scan_toggle()
        assert win._preview_total == 0
        assert win.tabs.currentWidget() is win._result_container

        _wait_idle(win)
        assert win.sheet_loader.pending == {}

    def test_startup_reload_queues_no_previews(self, window):
        """A fresh window over an old scan must not start rendering."""
        win, _repo, calls = window
        assert win.sheet_loader.pending == {}
        assert getattr(win, "_preview_total", 0) == 0
        _drain(win, timeout=1.0)
        assert calls == []

    def test_cancelled_scan_skips_previews(self, window):
        win, _repo, calls = window
        win._on_scan_finished({"status": "interrupted"})
        # No trustworthy pair list — results open immediately, no renders
        assert win._preview_total == 0
        assert win._rendering_previews is False
        assert win.tabs.currentWidget() is win._result_container
        _drain(win, timeout=1.0)
        assert calls == []


def test_exact_copies_share_one_sheet(tmp_path, qapp, monkeypatch):
    calls = []

    def fake_sheet(*args, **kwargs):
        time.sleep(0.2)
        calls.append(str(args[0]))
        return True

    monkeypatch.setattr(sheet_loader, "generate_contact_sheet", fake_sheet)
    cfg = Config(roots=[RootConfig(path=str(tmp_path))])
    cfg = replace(cfg, reporting=replace(cfg.reporting, output_directory=str(tmp_path / "reports")))
    repo = DatabaseRepository(tmp_path / "exact.db")
    scan_id = repo.create_scan("test")
    root_id = repo.get_or_create_root(str(tmp_path), str(tmp_path).lower())
    ids = []
    for i in range(3):
        video = tmp_path / f"v{i}.mp4"
        video.write_bytes(b"same" if i < 2 else b"x")
        ids.append(
            repo.create_file(
                root_id, str(video), str(video).lower(), video.name, ".mp4", 4, 1000 + i, scan_id
            )
        )
    repo.create_pair_comparison(scan_id, ids[0], ids[1], "v", "EXACT", 1.0, 0.0, 12)
    repo.create_pair_comparison(scan_id, ids[0], ids[2], "v", "EXACT", 1.0, 0.0, 12)
    repo.commit()

    win = gui_app.MainWindow(cfg, repo, tmp_path / "config.toml")
    win.reload_data()
    try:
        assert win._sheet_source_id(ids[1]) == ids[0]
        assert win._sheet_source_id(ids[2]) == ids[0]
        win._on_scan_finished({"status": "completed"})

        assert win._preview_total == 1
        pending_file_ids = {entry[0] for entry in win.sheet_loader.pending.values()}
        assert pending_file_ids == {ids[0]}
        _drain(win)
        assert win.tabs.isTabEnabled(win.tabs.indexOf(win._result_container)) is True
    finally:
        _close_window(win, repo)
