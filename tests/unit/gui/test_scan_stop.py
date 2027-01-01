"""Pause and stop land on the click, and the UI says so at once.

The token kills the extraction in flight instead of waiting for a 4K
fingerprint or a shift probe to finish. The bar stops predicting, the button
still reads "Stopping…", and a second click adds no line — the same rules as
before, now with nothing left running behind them.
"""

import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time  # noqa: E402

from PySide6.QtWidgets import (  # noqa: E402
    QApplication,  # noqa: E402
)

import akin_video_finder.gui.app as gui_app  # noqa: E402
from akin_video_finder.configuration.models import Config, RootConfig  # noqa: E402
from akin_video_finder.core.models import ProgressEvent  # noqa: E402
from akin_video_finder.gui import (
    scan_run,  # noqa: E402
)
from akin_video_finder.persistence.repository import DatabaseRepository  # noqa: E402


@pytest.fixture()
def qapp():
    return QApplication.instance() or QApplication([])


def _config(tmp_path):
    cfg = Config(roots=[RootConfig(path=str(tmp_path))])
    return replace(
        cfg, reporting=replace(cfg.reporting, output_directory=str(tmp_path / "reports"))
    )


@pytest.fixture
def window(tmp_path, qapp):
    created = []

    def _make():
        repo = DatabaseRepository(tmp_path / "v.db")
        win = gui_app.MainWindow(_config(tmp_path), repo, tmp_path / "config.toml")
        win.reload_data()
        created.append((win, repo))
        return win

    yield _make

    for win, repo in created:
        win._sheet_sweep.stop()
        win._sheet_sweep_idle.stop()
        win.sheet_loader.watchdog.stop()
        win.close()
        win.deleteLater()
        repo.close()


class _FakeWorker:
    """Just enough of a ScanWorker to answer a Pause or Stop click."""

    def __init__(self) -> None:
        self.cancels = 0
        self.pauses = 0
        self.resumes = 0

    def isRunning(self) -> bool:  # noqa: N802 - QThread's spelling
        return True

    def cancel(self) -> None:
        self.cancels += 1

    def pause(self) -> None:
        self.pauses += 1

    def resume(self) -> None:
        self.resumes += 1


def _event(phase, done, total=0, path=None):
    return ProgressEvent(
        phase=phase,
        completed_count=done,
        total_count=total or None,
        current_path=path,
        message=f"{phase} {done}/{total}" if total else "",
    )


def test_cancel_before_the_service_exists_is_replayed(tmp_path, qapp, monkeypatch):
    """A Stop clicked before run() reaches the service must still land."""
    created: list[object] = []

    class FakeRepo:
        def __init__(self, path):
            pass

        def commit(self):
            pass

        def close(self):
            pass

    class FakeService:
        def __init__(self, *args, **kwargs):
            self.cancels = 0
            created.append(self)

        def cancel(self):
            self.cancels += 1

        def scan(self):
            return {"status": "interrupted"}

    monkeypatch.setattr(scan_run, "DatabaseRepository", FakeRepo)
    monkeypatch.setattr(scan_run, "ScanService", FakeService)

    worker = scan_run.ScanWorker(_config(tmp_path), tmp_path / "v.db")
    worker.cancel()
    worker.run()

    assert len(created) == 1
    assert created[0].cancels == 1


def _records(win):
    return list(win._scan_log_records)


class TestTheStopIsAskedForOnce:
    def test_one_click_asks_the_engine_once(self, window):
        win = window()
        worker = _FakeWorker()
        win.scan_worker = worker
        win._cancel_scan()
        assert worker.cancels == 1

    def test_a_second_click_does_not_ask_again(self, window):
        # The button is inert after the first click; the guard is what makes
        # that true even for a click already queued when the state changed
        win = window()
        worker = _FakeWorker()
        win.scan_worker = worker
        win._cancel_scan()
        win._cancel_scan()
        assert worker.cancels == 1

    def test_the_log_gains_one_row_not_a_stack_of_them(self, window):
        win = window()
        win.scan_worker = _FakeWorker()
        win._cancel_scan()
        win._cancel_scan()
        rows = [r for r in _records(win) if "Stop requested" in r.text]
        assert len(rows) == 1


class TestPauseIsImmediate:
    def test_the_click_asks_the_worker_and_says_paused(self, window):
        win = window()
        worker = _FakeWorker()
        win.scan_worker = worker
        win._toggle_pause()
        assert worker.pauses == 1
        assert win.progress_phase_label.text() == "Paused"

    def test_the_row_says_the_file_in_progress_is_cancelled(self, window):
        win = window()
        win.scan_worker = _FakeWorker()
        win._toggle_pause()
        row = next(r for r in _records(win) if "Pause requested" in r.text)
        assert "cancelling the file in progress" in row.text


class TestThePauseDoesNotCountAsScanTime:
    """Wall time spent paused is not work time.

    The rate divides completed work by the phase's measured span, and the
    finished-scan line divides by the whole run. A pause left in either
    denominator reads as a scan that slowed down, and the remaining time
    grows by however long the user stepped away.
    """

    def test_the_estimate_after_a_resume_ignores_the_pause(self, window, monkeypatch):
        win = window()
        win.scan_worker = _FakeWorker()
        clock = [1_000.0]
        monkeypatch.setattr(time, "monotonic", lambda: clock[0])
        win._on_scan_progress(_event("probing", 100, 6449, "P:/v/a.mp4"))
        clock[0] += 5.0
        win._on_scan_progress(_event("probing", 1100, 6449, "P:/v/b.mp4"))
        assert "200 files/s" in win.progress_bar.format()
        # A thirty-second pause must not join the five seconds of real work
        clock[0] += 2.0
        win._toggle_pause()
        clock[0] += 30.0
        win._toggle_pause()
        assert win.scan_worker.resumes == 1
        clock[0] += 1.0
        win._on_scan_progress(_event("probing", 1200, 6449, "P:/v/c.mp4"))
        text = win.progress_bar.format()
        assert "138 files/s" in text
        assert "~38 s left" in text

    def test_the_finished_scan_line_ignores_the_pause(self, window, monkeypatch):
        win = window()
        win.scan_worker = _FakeWorker()
        clock = [1_000.0]
        monkeypatch.setattr(time, "monotonic", lambda: clock[0])
        win._scan_started = clock[0]
        clock[0] += 10.0
        win._toggle_pause()
        clock[0] += 40.0
        win._toggle_pause()
        clock[0] += 10.0
        win._log_scan_summary({"status": "completed"})
        headline = next(r for r in _records(win) if "Scan finished" in r.text)
        assert "20.0 s" in headline.text

    def test_the_bar_says_paused_instead_of_predicting(self, window):
        win = window()
        win.scan_worker = _FakeWorker()
        win._on_scan_progress(_event("probing", 100, 6449, "P:/v/a.mp4"))
        win._bar_counts = ("probing", 100, 6449)
        win._toggle_pause()
        win._refresh_bar_text()
        shown = win.progress_bar.format()
        assert "100/6,449" in shown
        assert "paused" in shown
        assert "left" not in shown

    def test_the_meta_line_says_paused_too(self, window):
        win = window()
        win.scan_worker = _FakeWorker()
        win._on_scan_progress(_event("probing", 100, 6449, "P:/v/a.mp4"))
        win._toggle_pause()
        win._refresh_bar_text()
        meta = win.progress_meta_label.text()
        assert "100 of 6,449" in meta
        assert "paused" in meta
        assert "left" not in meta

    def test_the_phase_row_ignores_the_pause(self, window, monkeypatch):
        win = window()
        win.scan_worker = _FakeWorker()
        clock = [1_000.0]
        monkeypatch.setattr(time, "monotonic", lambda: clock[0])
        win._on_scan_progress(_event("probing", 100, 6449, "P:/v/a.mp4"))
        clock[0] += 10.0
        win._toggle_pause()
        clock[0] += 30.0
        win._toggle_pause()
        clock[0] += 10.0
        win._close_phase_log()
        row = next(r for r in _records(win) if r.level == "phase" and r.stage == "probing")
        assert "20.0 s" in row.text

    def test_two_pauses_are_both_excluded(self, window, monkeypatch):
        win = window()
        win.scan_worker = _FakeWorker()
        clock = [1_000.0]
        monkeypatch.setattr(time, "monotonic", lambda: clock[0])
        win._on_scan_progress(_event("probing", 100, 6449, "P:/v/a.mp4"))
        clock[0] += 5.0
        win._on_scan_progress(_event("probing", 1100, 6449, "P:/v/b.mp4"))
        assert "200 files/s" in win.progress_bar.format()
        clock[0] += 2.0
        win._toggle_pause()
        clock[0] += 30.0
        win._toggle_pause()
        clock[0] += 2.0
        win._toggle_pause()
        clock[0] += 30.0
        win._toggle_pause()
        clock[0] += 1.0
        win._on_scan_progress(_event("probing", 1200, 6449, "P:/v/c.mp4"))
        text = win.progress_bar.format()
        assert "110 files/s" in text
        assert "~1 min left" in text

    def test_a_stop_while_paused_ignores_the_pause(self, window, monkeypatch):
        win = window()
        win.scan_worker = _FakeWorker()
        clock = [1_000.0]
        monkeypatch.setattr(time, "monotonic", lambda: clock[0])
        win._scan_started = clock[0]
        clock[0] += 10.0
        win._toggle_pause()
        clock[0] += 30.0
        win._cancel_scan()
        clock[0] += 10.0
        win._on_scan_finished({"status": "interrupted"})
        headline = next(r for r in _records(win) if "Scan stopped" in r.text)
        assert "10.0 s" in headline.text

    def test_the_clock_shift_moves_every_reading_timestamp(self, window):
        win = window()
        win._scan_started = 1_000.0
        win._phase_log = {"started": 1_000.0, "last_progress_at": 1_005.0}
        win._scan_paused_at = 1_010.0
        win._resume_scan_clock(1_040.0)
        assert win._scan_started == 1_030.0
        assert win._phase_log["started"] == 1_030.0
        assert win._phase_log["last_progress_at"] == 1_035.0
        assert win._scan_paused_at is None

    def test_a_timestamp_set_after_the_pause_click_moves_to_the_resume(self, window):
        win = window()
        win._scan_started = 1_000.0
        win._phase_log = {"started": 1_000.0, "last_progress_at": 1_015.0}
        win._scan_paused_at = 1_010.0
        win._resume_scan_clock(1_040.0)
        assert win._scan_started == 1_030.0
        assert win._phase_log["last_progress_at"] == 1_040.0


class TestThePauseStopsTheBar:
    def test_the_value_freezes_where_the_click_found_it(self, window):
        win = window()
        win._progress_shown = 10.0
        win._progress_peak = 40.0
        win._scan_paused = True
        win.progress_bar.setMaximum(1000)
        win._tick_progress()
        assert win._progress_shown == 10.0
        assert win.progress_bar.value() == 100

    def test_the_creep_stops_with_the_pause(self, window):
        win = window()
        win._progress_shown = 40.0
        win._progress_peak = 40.0
        win._scan_paused = True
        win._tick_progress()
        assert win._progress_shown == 40.0

    def test_the_click_replaces_the_rate_with_paused_at_once(self, window):
        win = window()
        win.scan_worker = _FakeWorker()
        win._on_scan_progress(_event("probing", 100, 6449, "P:/v/a.mp4"))
        win._toggle_pause()
        shown = win.progress_bar.format()
        assert "100/6,449" in shown
        assert "paused" in shown
        assert "left" not in shown

    def test_a_late_event_updates_the_counts_but_not_the_value(self, window):
        win = window()
        win.scan_worker = _FakeWorker()
        win._on_scan_progress(_event("probing", 100, 6449, "P:/v/a.mp4"))
        win._toggle_pause()
        win._progress_shown = 10.0
        win._progress_peak = 10.0
        win._on_scan_progress(_event("probing", 200, 6449, "P:/v/b.mp4"))
        win._tick_progress()
        assert win._progress_shown == 10.0
        shown = win.progress_bar.format()
        assert "200/6,449" in shown
        assert "paused" in shown

    def test_resume_restores_the_reading(self, window):
        win = window()
        win.scan_worker = _FakeWorker()
        win._on_scan_progress(_event("probing", 100, 6449, "P:/v/a.mp4"))
        win._toggle_pause()
        win._toggle_pause()
        shown = win.progress_bar.format()
        assert "paused" not in shown


class TestTheStopSaysWhereItLands:
    def test_the_row_names_the_cancellation(self, window):
        win = window()
        win.scan_worker = _FakeWorker()
        win._cancel_scan()
        row = next(r for r in _records(win) if "Stop requested" in r.text)
        assert "cancelling the file in progress" in row.text

    def test_the_row_belongs_to_the_scan_not_to_a_phase(self, window):
        # A pill saying COMPARE would tie the stop to whichever phase happened
        # to be running; a stop is a scan-level action
        win = window()
        win.scan_worker = _FakeWorker()
        win._cancel_scan()
        row = next(r for r in _records(win) if "Stop requested" in r.text)
        assert row.stage == "scan"
        assert row.level == "info"

    def test_the_button_says_stopping_and_takes_no_more_clicks(self, window):
        win = window()
        win.scan_worker = _FakeWorker()
        win._cancel_scan()
        assert "Stopping" in win.scan_button.text()
        assert not win.scan_button.isEnabled()


class TestTheBarStopsPredicting:
    def test_a_rate_and_an_estimate_give_way_to_the_state(self, window):
        win = window()
        win.scan_worker = _FakeWorker()
        win._cancel_scan()
        win._bar_counts = ("probing", 120, 400)
        win._refresh_bar_text()
        shown = win.progress_bar.format()
        assert "120/400" in shown
        assert "stopping" in shown
        # Both of these promise work the stop just withdrew
        assert "left" not in shown
        assert "/s" not in shown and "/min" not in shown

    def test_the_ease_toward_the_peak_still_runs(self, window):
        # Only the open-ended creep stops: a bar owed real progress should
        # still show it after a stop, because those units did finish
        win = window()
        win._stopping = True
        win._progress_shown = 10.0
        win._progress_peak = 40.0
        win._tick_progress()
        assert win._progress_shown > 10.0

    def test_the_creep_stops_with_the_scan(self, window):
        win = window()
        win._stopping = True
        win._progress_shown = 40.0
        win._progress_peak = 40.0
        win.progress_bar.setMaximum(1000)
        win._tick_progress()
        assert win._progress_shown == 40.0
        assert win.progress_bar.value() == 400


class TestTheStopIsOver:
    def test_an_idle_window_hands_the_button_back(self, window):
        win = window()
        win.scan_worker = _FakeWorker()
        win._cancel_scan()
        win._set_progress_idle()
        assert win._stopping is False
        assert win.scan_button.isEnabled()

    def test_a_finished_scan_hands_the_button_back(self, window):
        # Previews keep the button repurposed as "Stop", so the restore has to
        # happen where the scan ends rather than only on the idle path
        win = window()
        win.scan_worker = _FakeWorker()
        win._cancel_scan()
        win._on_scan_finished({"status": "interrupted"})
        assert win._stopping is False
        assert win.scan_button.isEnabled()
