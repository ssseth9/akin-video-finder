"""Scan worker, progress log, and completion handling."""

from __future__ import annotations

import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QThread, QTimer, Signal
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from akin_video_finder.application.scan_service import ScanService
from akin_video_finder.configuration.models import Config
from akin_video_finder.core.models import ProgressEvent, ScanStatus
from akin_video_finder.gui.formatting import _count, _duration, _join_and, _path_in, _ui_color
from akin_video_finder.gui.resources import _resource_path
from akin_video_finder.gui.scan_log import (
    _BAR_REFRESH_SECONDS,
    _CURRENT_NAME_SECONDS,
    _ETA_MIN_SECONDS,
    _LOG_EMPTY_TEXT,
    _LOG_EVENT_MARK_COLORS,
    _LOG_EVENT_MARKS,
    _LOG_FILTER_EMPTY_TEXT,
    _LOG_GAP,
    _LOG_GAP_HTML,
    _LOG_MESSAGE_COLORS,
    _LOG_MUTED,
    _LOG_SKIP_PHASES,
    _LOG_STAMP_COLOR,
    _LOG_STAMP_FORMAT,
    _MIN_RATE_PER_MINUTE,
    _PATH_START,
    _PHASE_STARTS,
    _PHASE_UNITS,
    _PHASE_WEIGHTS,
    _SCAN_LOG_MAX_RECORDS,
    _SCAN_LOG_MAX_ROWS,
    _SCAN_STARTED_ROW,
    _bar_message,
    _eta_text,
    _event_text,
    _level_color,
    _log_html,
    _log_path_html,
    _LogEntry,
    _phase_column,
    _phase_label,
    _phase_stalled,
    _rate_text,
    _stage_for_message,
    _tidy_drive_letters,
)
from akin_video_finder.gui.scan_sound import play_scan_complete
from akin_video_finder.gui.ui_utils import _reveal_in_explorer
from akin_video_finder.gui.window_state import WindowStateMixin
from akin_video_finder.persistence.repository import DatabaseRepository

logger = logging.getLogger(__name__)


class ScanWorker(QThread):
    """Runs ScanService in a background thread with its own repository."""

    progress = Signal(object)  # ProgressEvent
    finished_scan = Signal(dict)

    def __init__(self, config: Config, db_path: Path) -> None:
        super().__init__()
        self.config = config
        self.db_path = db_path
        self.service: ScanService | None = None
        self._cancel_requested = False
        self._pause_requested = False

    def run(self) -> None:
        repository = DatabaseRepository(self.db_path)
        try:
            self.service = ScanService(
                self.config, repository, progress_callback=self.progress.emit
            )
            # A Stop clicked before run() reached this point used to be lost
            # because cancel() had no service to forward to.
            if self._cancel_requested:
                self.service.cancel()
            if self._pause_requested:
                self.service.pause()
            result = self.service.scan()
            repository.commit()
            self.finished_scan.emit(result)
        except Exception:
            logger.exception("Scan failed")
            self.finished_scan.emit({"status": "error"})
        finally:
            repository.close()

    def cancel(self) -> None:
        self._cancel_requested = True
        if self.service:
            self.service.cancel()

    def pause(self) -> None:
        """Pause now, cancelling the extraction in flight."""
        self._pause_requested = True
        if self.service:
            self.service.pause()

    def resume(self) -> None:
        """Resume a paused scan."""
        self._pause_requested = False
        if self.service:
            self.service.resume()


class _ScanRunMixin(WindowStateMixin):
    """Scan worker, progress log, and completion handling."""

    def _on_scan_toggle(self: Any) -> None:
        # Previews belong to the finished scan. Check them first: the QThread
        # can still report running for a moment after finished_scan, and
        # cancelling it would leave the preview phase without its Stop route.
        if getattr(self, "_rendering_previews", False):
            # "Stop" during the preview phase = skip the remaining
            # renders: clearing pending stales every queued job (worker
            # pull → entry gone → skip); in-flight jobs still finish
            self._preview_paths = set()
            self.sheet_loader.cancel_pending()
            self._on_pending_changed(0)
        elif self.scan_worker and self.scan_worker.isRunning():
            self._cancel_scan()
        else:
            self._start_scan()

    def _sync_scan_controls(self: Any) -> None:
        """Gate both Scan buttons on whether a folder is selected.

        An empty root list is a real state — a fresh install has no folders
        yet, and the last one may be removed before another is added. Starting
        a scan that walks nothing used to report "no duplicates" for a library
        that was never looked at; the buttons now say what is missing instead.
        """
        self._has_roots = bool(self.config.roots)
        running = bool(self.scan_worker and self.scan_worker.isRunning())
        previewing = bool(getattr(self, "_rendering_previews", False))
        now = getattr(self, "scan_now_button", None)
        health = getattr(self, "_video_tool_health", None)
        tools_blocked = health is not None and health.blocks_scan(self.config.matching.enabled)
        tool_tip = ""
        if tools_blocked and health is not None:
            kinds = health.missing_for_scan(self.config.matching.enabled)
            names = " and ".join(health.status_for(kind).display_name for kind in kinds)
            verb = "is" if len(kinds) == 1 else "are"
            tool_tip = f"{names} {verb} missing. Click to install or locate FFmpeg."
        if now is not None:
            now.setEnabled(self._has_roots and not running and not previewing)
            if not self._has_roots:
                now.setToolTip("Add a folder to scan first.")
            else:
                now.setToolTip(tool_tip)
        stop = getattr(self, "scan_button", None)
        if stop is not None:
            # While a scan or its preview phase runs this button is the Stop
            # control, so only the "stopping already" state disables it
            stop.setEnabled(self._has_roots and not self._stopping)
            if not self._has_roots:
                stop.setToolTip("Add a folder to scan first.")
            elif tool_tip:
                stop.setToolTip(tool_tip)

    def _set_progress_idle(self: Any) -> None:
        """Return the bottom bar to the last-scan summary and hide the panel."""
        if getattr(self, "_progress_timer", None) is not None:
            self._progress_timer.stop()
        self._stopping = False
        self._scan_paused = False
        self._scan_paused_at = None
        self._active_root = None
        button = getattr(self, "scan_button", None)
        if button is not None:
            button.setText("■ Stop")
        pause = getattr(self, "pause_button", None)
        if pause is not None:
            pause.setText("❚❚ Pause")
            pause.setEnabled(True)
        panel = getattr(self, "_progress_panel", None)
        strip = getattr(self, "_status_strip", None)
        if panel is not None:
            panel.hide()
        if strip is not None:
            strip.show()
        bar = getattr(self, "progress_bar", None)
        if bar is not None:
            bar.setMaximum(1000)
            bar.setValue(0)
            bar.setFormat("%p%")
            bar.setVisible(False)
        if getattr(self, "progress_phase_label", None) is not None:
            self.progress_phase_label.setText("")
            self.progress_meta_label.setText("")
            self.progress_percent_label.setText("")
        self._clear_current_file()
        if getattr(self, "current_file_label", None) is not None:
            self.current_file_label.setVisible(False)
        self._sync_scan_controls()

    def _start_scan(self: Any) -> None:
        if self.scan_worker and self.scan_worker.isRunning():
            return
        if not self.config.roots:
            # Nothing to walk: the status strip says what to do instead of
            # letting the scan create a row that reports zero files
            self._show_status_message("Add a folder to scan first.", 5000)
            self._sync_scan_controls()
            return
        health = self._refresh_video_tools(adopt=True)
        if health.blocks_scan(self.config.matching.enabled):
            self._show_tool_setup_dialog()
            self._sync_scan_controls()
            return
        self._stopping = False
        self._scan_paused = False
        self._scan_paused_at = None
        self._active_root = None
        self.scan_button.setEnabled(True)
        self.scan_button.setText("■ Stop")
        self.scan_button.setToolTip("Stops the scan — everything scanned so far stays cached")
        if getattr(self, "pause_button", None) is not None:
            self.pause_button.setText("❚❚ Pause")
            self.pause_button.setEnabled(True)
        self._last_phase = None
        self._progress_peak = 0.0
        self._progress_shown = 0.0
        self._bar_counts = None
        self._bar_refresh_at = 0.0
        if getattr(self, "_status_strip", None) is not None:
            self._status_strip.hide()
        if getattr(self, "_progress_panel", None) is not None:
            self._progress_panel.show()
        self.progress_phase_label.setText("Starting…")
        self.progress_meta_label.setText("")
        self.progress_percent_label.setText("0%")
        self.scan_now_button.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setMaximum(1000)  # tenths for smooth motion
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%p%")
        self._clear_current_file()
        self.current_file_label.setVisible(True)
        if not hasattr(self, "_progress_timer"):
            self._progress_timer = QTimer(self)
            self._progress_timer.setInterval(40)
            self._progress_timer.timeout.connect(self._tick_progress)
        self._progress_timer.start()
        self._scan_started = time.monotonic()
        self._phase_log = None
        self._begin_scan_log()
        self.tabs.setCurrentWidget(self._log_tab)
        self._cancel_page_gate()
        self._previews_ready_for_review = False
        self._scan_active = True
        self.scan_worker = ScanWorker(self.config, Path(self.config.database.path))
        self.scan_worker.progress.connect(self._on_scan_progress)
        self.scan_worker.finished_scan.connect(self._on_scan_finished)
        # The QThread is still running for a moment after finished_scan is
        # delivered; a waiting appearance change must not rebuild the window
        # and destroy the worker under itself. Test doubles need not expose
        # QThread's finished signal.
        finished = getattr(self.scan_worker, "finished", None)
        if finished is not None:
            finished.connect(self._on_scan_worker_finished)
        self.scan_worker.start()

    def _on_scan_worker_finished(self: Any) -> None:
        """Release the worker reference once the thread has really stopped."""
        self._apply_pending_appearance()
        worker = self.scan_worker
        if worker is not None:
            is_running = getattr(worker, "isRunning", lambda: False)()
            if not is_running:
                self.scan_worker = None
        self._sync_scan_controls()

    def _toggle_pause(self: Any) -> None:
        """Pause or resume the current scan without discarding work."""
        if getattr(self, "_rendering_previews", False):
            return
        if self.scan_worker is None or not self.scan_worker.isRunning() or self._stopping:
            return
        if getattr(self, "_scan_paused", False):
            now = time.monotonic()
            self.scan_worker.resume()
            self._resume_scan_clock(now)
            self._scan_paused = False
            self.pause_button.setText("❚❚ Pause")
            self.progress_phase_label.setText("Resuming…")
            self._refresh_bar_text()
            self._log("Scan resumed", level="info", stage="scan")
        else:
            self._scan_paused_at = time.monotonic()
            self.scan_worker.pause()
            self._scan_paused = True
            self.pause_button.setText("▶ Resume")
            self.progress_phase_label.setText("Paused")
            self._refresh_bar_text()
            self._log(
                "Pause requested — cancelling the file in progress",
                level="info",
                stage="scan",
            )

    def _resume_scan_clock(self: Any, now: float) -> None:
        """Drop the paused interval from the measured scan time.

        The rate and the remaining-time reading divide completed work by the
        phase's measured span, and the finished-scan line divides by the whole
        run; wall-clock time spent paused is work time in neither. Every
        timestamp the readings use is moved forward by the pause at resume, so
        the next event measures the same span it would have without the pause.
        A timestamp set while the pause was already pending is moved to the
        resume itself: no work time passed after the click.
        """
        paused_at = getattr(self, "_scan_paused_at", None)
        self._scan_paused_at = None
        if paused_at is None or now <= paused_at:
            return

        def shift(stamp: float) -> float:
            return stamp + (now - paused_at) if stamp <= paused_at else now

        started = getattr(self, "_scan_started", 0.0)
        if started:
            self._scan_started = shift(started)
        state = getattr(self, "_phase_log", None)
        if state is not None:
            state["started"] = shift(state["started"])
            state["last_progress_at"] = shift(state["last_progress_at"])

    def _cancel_scan(self: Any) -> None:
        """Stop now, aborting the operation in flight.

        The cancel token kills the child process the scan is waiting on — the
        fingerprint of a long 4K film is one ffmpeg run, and it used to finish
        first, seconds of work on a warm disk and more on a cold one. The
        button changes state at once and a second click adds no line: the same
        "a stop is a state, not a click" rule, now landing at the click
        (`context/scan-progress.md`, "A stop is a state, not a click").
        """
        if self.scan_worker is None or self._stopping:
            return
        self.scan_worker.cancel()
        self._stopping = True
        if getattr(self, "pause_button", None) is not None:
            self.pause_button.setEnabled(False)
        self.scan_button.setText("■  Stopping…")
        self.scan_button.setToolTip(
            "Cancelling the file in progress — everything scanned so far stays cached"
        )
        self.scan_button.setEnabled(False)
        self._log(
            "Stop requested — cancelling the file in progress",
            level="info",
            stage="scan",
        )

    # ----- scan log --------------------------------------------------------

    def _log(
        self: Any,
        message: str,
        *,
        level: str = "info",
        path: str | None = None,
        stage: str | None = None,
    ) -> None:
        """Record one scan-log row and show it if the filters allow.

        The record is kept whether or not it is visible — flipping the
        Files box on has to reveal the per-file rows of the scan that has
        already run, not just of the next one.
        """
        entry = _LogEntry(
            stamp=datetime.now().strftime(_LOG_STAMP_FORMAT)[:-3],
            # One volume, one spelling: a scan may hand back "e:\vids" and
            # "E:\vids" for the same folder, and a log that shows both looks
            # like it is talking about two disks
            text=_tidy_drive_letters(message),
            level=level,
            path=path,
            stage=stage,
        )
        records = self._scan_log_records
        records.append(entry)
        if len(records) > _SCAN_LOG_MAX_RECORDS:
            excess = len(records) - _SCAN_LOG_MAX_RECORDS
            for dropped in records[:excess]:
                if self._log_matches(dropped):
                    self._log_matching = max(0, self._log_matching - 1)
            del records[:excess]
        if not self._log_matches(entry):
            # Still worth a footer refresh: the hidden count just moved
            self._refresh_log_footer()
            return
        self._log_matching += 1
        if hasattr(self, "scan_log"):
            self._append_log_row(entry)
        self._refresh_log_footer()

    def _log_matches(self: Any, entry: _LogEntry) -> bool:
        """Would this row pass the current filters?"""
        files_box = getattr(self, "_log_files_box", None)
        if entry.level == "detail" and (files_box is None or not files_box.isChecked()):
            return False
        errors_box = getattr(self, "_log_errors_box", None)
        if (
            errors_box is not None
            and errors_box.isChecked()
            and entry.level not in ("warn", "error")
        ):
            return False
        edit = getattr(self, "_log_filter", None)
        needle = edit.text().strip().lower() if edit is not None else ""
        if not needle:
            return True
        haystack = entry.text.lower()
        if entry.stage:
            haystack += " " + _phase_label(entry.stage).lower()
        return needle in haystack

    def _log_row_html(self: Any, entry: _LogEntry) -> str:
        """One row as timestamp + rail/event.

        The stage no longer has a pill column: the rail's node and `├` marks
        already say a row belongs to the phase above it, and a green stage
        pill sitting beside an error read as a success state.  The phase
        label is kept in the entry so the path/phase/message filter can find
        it even though it is not printed.
        """
        stamp = _ui_color(*_LOG_STAMP_COLOR)
        return (
            f'<span style="color:{stamp}">{entry.stamp}</span>'
            f"{_LOG_GAP_HTML}"
            f"{self._log_event_html(entry)}"
        )

    def _log_event_html(self: Any, entry: _LogEntry) -> str:
        """The event column: the level's mark, then the row's text.

        The mockup's three message styles: a banner is the brightest text on
        the row, a metric is the one green thing, and a path is split so its
        folders recede and its file name stands out.
        """
        mark = _LOG_EVENT_MARKS.get(entry.level, "│")
        mark_color = _ui_color(*_LOG_EVENT_MARK_COLORS.get(entry.level, _LOG_MUTED))
        text = _event_text(entry)
        if entry.level == "heading":
            color = _ui_color(*_LOG_MESSAGE_COLORS["banner"])
            body = f'<span style="color:{color}">{_log_html(text)}</span>'
        elif entry.level == "phase":
            color = _ui_color(*_LOG_MESSAGE_COLORS["metric"])
            body = f'<span style="color:{color}">{_log_html(text)}</span>'
        elif entry.level == "detail" and _PATH_START.match(text):
            body = _log_path_html(text)
        elif entry.level == "detail":
            color = _ui_color(*_LOG_MESSAGE_COLORS["text"])
            body = f'<span style="color:{color}">{_log_html(text)}</span>'
        elif entry.level in ("warn", "error"):
            color = _level_color(entry.level)
            body = f'<span style="color:{color}">{_log_html(text)}</span>'
        else:
            color = _ui_color(*_LOG_MESSAGE_COLORS["text"])
            body = f'<span style="color:{color}">{_log_html(text)}</span>'
        return f'<span style="color:{mark_color}">{mark}</span> {body}'

    def _append_log_row(self: Any, entry: _LogEntry) -> None:
        bar = self.scan_log.verticalScrollBar()
        # Someone reading further up must not be yanked back down by rows
        # arriving behind their back
        follow = bar.value() >= bar.maximum() - 4
        kept = bar.value()
        self.scan_log.appendHtml(self._log_row_html(entry))
        self._log_rendered.append(entry)
        if len(self._log_rendered) > _SCAN_LOG_MAX_ROWS:
            del self._log_rendered[: len(self._log_rendered) - _SCAN_LOG_MAX_ROWS]
        if not follow:
            bar.setValue(min(kept, bar.maximum()))

    def _render_log(self: Any, *_args: Any) -> None:
        """Rebuild the visible rows — the filters changed."""
        if not hasattr(self, "scan_log"):
            return
        bar = self.scan_log.verticalScrollBar()
        follow = bar.value() >= bar.maximum() - 4
        visible = [e for e in self._scan_log_records if self._log_matches(e)]
        self._log_matching = len(visible)
        self._log_rendered = visible[-_SCAN_LOG_MAX_ROWS:]
        self.scan_log.setPlaceholderText(
            _LOG_FILTER_EMPTY_TEXT if self._scan_log_records and not visible else _LOG_EMPTY_TEXT
        )
        self.scan_log.clear()
        if self._log_rendered:
            # One append for the batch, not one per row: appendHtml parses
            # its argument each time, and 0.12 ms a row turns a filter
            # change into a 2.4 s freeze at 20,000 rows (measured). The
            # <p> wrapper keeps one block per row, so block n is still
            # record n.
            self.scan_log.appendHtml(
                "".join(f"<p>{self._log_row_html(e)}</p>" for e in self._log_rendered)
            )
        bar.setValue(bar.maximum() if follow else min(bar.value(), bar.maximum()))
        self._refresh_log_footer()

    def _refresh_log_footer(self: Any) -> None:
        """Say how much of the log is on screen, and why the rest is not."""
        if not hasattr(self, "_log_footer"):
            return
        total = len(self._scan_log_records)
        matching = self._log_matching
        shown = len(self._log_rendered)
        copy_button = getattr(self, "_copy_log_button", None)
        if copy_button is not None:
            copy_button.setEnabled(bool(shown))
        save_button = getattr(self, "_save_log_button", None)
        if save_button is not None:
            save_button.setEnabled(bool(total))
        if not total:
            self._log_footer.setText("")
            return
        filter_text = ""
        if getattr(self, "_log_filter", None) is not None:
            filter_text = self._log_filter.text().strip()
        errors_only = bool(
            getattr(self, "_log_errors_box", None) and self._log_errors_box.isChecked()
        )
        files_hidden = bool(
            getattr(self, "_log_files_box", None) and not self._log_files_box.isChecked()
        )
        if filter_text:
            detail = filter_text
        elif errors_only:
            detail = "Errors only"
        elif files_hidden:
            detail = "File rows hidden"
        else:
            detail = "No filter"
        if matching < total or detail != "No filter" or shown < matching:
            text = f"{shown:,} of {total:,} lines shown · {detail}"
        else:
            text = f"{shown:,} lines shown · No filter"
        # The log refreshes this for every hidden row too — keep it cheap
        if text != self._log_footer.text():
            self._log_footer.setText(text)

    def _log_record_for_block(self: Any, block: int) -> _LogEntry | None:
        # Qt reuses its first block on the first append — the offset keeps
        # block numbers mapped to records either way
        index = block - (self.scan_log.blockCount() - len(self._log_rendered))
        if 0 <= index < len(self._log_rendered):
            entry: _LogEntry = self._log_rendered[index]
            return entry
        return None

    def _log_row_has_target(self: Any, block: int) -> bool:
        entry = self._log_record_for_block(block)
        return entry is not None and bool(entry.path)

    def _on_log_row_activated(self: Any, block: int) -> None:
        entry = self._log_record_for_block(block)
        if entry is not None and entry.path:
            self._reveal_log_path(entry.path)

    def _reveal_log_path(self: Any, path: str) -> None:
        """Show a logged file — or, when it is gone, the folder it was in."""
        if not _reveal_in_explorer(Path(path)):
            self._show_status_message(f"Not found: {path}", 5000)

    def _log_lines(self: Any, entries: list[_LogEntry]) -> str:
        return "\n".join(f"{e.stamp}{_LOG_GAP}{e.text}" for e in entries)

    def _copy_log(self: Any) -> None:
        QApplication.clipboard().setText(self._log_lines(self._log_rendered))
        self._show_status_message(
            f"Copied {_count(len(self._log_rendered), 'line')} to the clipboard", 3000
        )

    def _save_log(self: Any) -> None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        default = Path(self.config.reporting.output_directory) / f"scan-log-{stamp}.txt"
        path, _ = QFileDialog.getSaveFileName(self, "Save scan log", str(default), "Text (*.txt)")
        if not path:
            return
        if not path.lower().endswith(".txt"):
            path += ".txt"
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(self._log_lines(self._scan_log_records) + "\n", encoding="utf-8")
        except OSError as e:
            QMessageBox.warning(self, "Save failed", str(e))
            return
        self._show_status_message(f"Scan log saved to {path}", 5000)

    def _begin_scan_log(self: Any) -> None:
        """Start the log over: a second scan opens on its own rows.

        The previous run's lines used to be kept, on the theory that a scan
        which dies and gets restarted is exactly when they matter. What that
        produced was a rescan whose log opened on a page of rows about the
        library as it was *before* the rescan, with the new run's first
        banners somewhere below the fold. The record of a finished scan is its
        report file and "Save log"; this widget is the live view of the scan
        that is running.
        """
        self._scan_log_records.clear()
        self._log_rendered.clear()
        self._log_matching = 0
        if hasattr(self, "scan_log"):
            self.scan_log.clear()
        self._log(_SCAN_STARTED_ROW, level="heading", stage="scan")

    def _close_phase_log(self: Any) -> None:
        """Finish the running phase row: how much it did, how long it took."""
        state = self._phase_log
        self._phase_log = None
        if state is None:
            return
        elapsed = _duration(time.monotonic() - state["started"])
        done = state["done"]
        unit = _PHASE_UNITS.get(state["phase"], "file")
        note = f"{_count(done, unit)} in " if done else ""
        # Same column as the rows above it: two spaces here put "Finding
        # lookalikes  585,728 pairs" four columns left of them
        label = _phase_column(state["phase"])
        self._log(f"{label}{note}{elapsed}", level="phase", stage=state["phase"])

    def _tick_progress(self: Any) -> None:
        """Ease the bar toward the last event target (~25fps) plus a
        slow creep while waiting — motion reads as progress instead of
        discrete jumps. Reduced motion snaps to the target and never
        creeps: the bar then moves only when a real event lands. A pause
        holds the bar where the click found it: the counts and the
        "paused" reading still update, but the value does not move."""
        target = self._progress_peak
        if not getattr(self, "_scan_paused", False):
            if self.config.appearance.reduce_motion:
                self._progress_shown = target
            elif self._progress_shown < target:
                self._progress_shown = min(
                    target,
                    self._progress_shown + max(0.2, (target - self._progress_shown) * 0.12),
                )
            elif not self._stopping and self._progress_shown < min(97.0, target + 4.0):
                # The creep exists to make a phase that is thinking look alive.
                # Once Stop is requested there is nothing left to keep alive, and
                # a bar still creeping toward a number nobody will reach is the
                # same lie the ETA would be
                self._progress_shown += 0.05
        self.progress_bar.setValue(round(self._progress_shown * 10))
        label = getattr(self, "progress_percent_label", None)
        if label is not None:
            label.setText(f"{self._progress_shown:.0f}%")
        # The reading is checked against the clock, not only when an event
        # arrives: a phase stuck on one slow unit emits none, and its last
        # "~2 s left" must not stay frozen on the bar for as long as the unit
        # takes
        now = time.monotonic()
        if now - self._bar_refresh_at >= _BAR_REFRESH_SECONDS:
            self._bar_refresh_at = now
            self._refresh_bar_text()
        if target >= 100.0 and self._progress_shown >= 100.0:
            self._progress_timer.stop()

    def _on_scan_progress(self: Any, event: ProgressEvent) -> None:
        if self._closing:
            return
        if event.current_root:
            self._active_root = event.current_root
        if event.phase != self._last_phase:
            self._close_phase_log()
            self._last_phase = event.phase
            # A phase that names no files — blocking, verifying — would
            # otherwise leave the previous phase's file name on the bar
            self._clear_current_file()
            # Until the new phase's own reading arrives the timer must not
            # repaint the previous phase's numbers
            self._bar_counts = None
            if event.phase in _LOG_SKIP_PHASES:
                self._phase_log = None
            else:
                self._log(_phase_label(event.phase), level="heading", stage=event.phase)
                opened = time.monotonic()
                self._phase_log = {
                    "phase": event.phase,
                    "started": opened,
                    "start_done": event.completed_count,
                    "done": event.completed_count,
                    # The rate's baseline is the count at the phase's first
                    # event, because the counter opens at the cache's answer;
                    # the progress fields feed the stall guard
                    "last_progress_count": event.completed_count,
                    "last_progress_at": opened,
                    "max_interval": 0.0,
                }
        frac = event.completed_count / event.total_count if event.total_count else 0.0
        overall = (
            _PHASE_STARTS.get(event.phase, self._progress_peak)
            + _PHASE_WEIGHTS.get(event.phase, 0) * frac
        )
        if event.phase == "completed":
            overall = 100.0
        # Monotonic — a phase may emit several counted passes (visual
        # then audio fingerprints) without the bar regressing
        self._progress_peak = max(self._progress_peak, overall)
        if event.total_count:
            self._bar_counts = (event.phase, event.completed_count, event.total_count)
            self.progress_bar.setFormat(f"{self._bar_text(*self._bar_counts)}   %p%")
        else:
            # No counter to repaint: the message (if any) is the whole story
            self._bar_counts = None
            if event.message:
                text = _bar_message(event.message, event.current_root)
                self.progress_bar.setFormat(f"{_phase_label(event.phase)}   {text}   %p%")
        self._update_current_file(event)
        self.progress_phase_label.setText(_phase_label(event.phase))
        if event.total_count:
            self.progress_meta_label.setText(
                self._bar_meta_text(event.phase, event.completed_count, event.total_count)
            )
        elif event.message:
            self.progress_meta_label.setText(_bar_message(event.message, event.current_root))
        else:
            self.progress_meta_label.setText("")
        self._log_progress_row(event)

    def _bar_text(self: Any, phase: str, completed: int, total: int) -> str:
        """What the progress bar says while a phase runs: phase, counts, rate,
        and roughly how long the rest of the phase needs.

        The live reading belongs here rather than in the log. A log row every
        five seconds repeating the bar's own count tripled the log's length
        and gave it nothing you could read it for afterwards; the bar updates
        in place, and the phase's result row carries the totals once it ends.

        Takes the last counted event's numbers rather than the event itself:
        the timer repaints the same reading while no event arrives, and the
        stall guard withdraws the rate and the estimate once the wait is
        longer than the phase's own gaps can explain.

        A request to stop replaces the rate and the estimate with the word
        "stopping": both of them describe work that will not be finished, and
        the counts themselves stay because they are still true.
        """
        pieces = [
            _phase_label(phase),
            f"{completed:,}/{total:,}",
        ]
        if completed < total:
            now = time.monotonic()
            if self._stopping:
                # A rate measures how fast the work goes and an estimate
                # promises when it ends; a stop withdraws both. What is left
                # is a state, and it is the only true thing to say
                pieces.append("stopping")
                return "   ".join(pieces)
            if getattr(self, "_scan_paused", False):
                # No unit is finishing while the scan is held; a rate and a
                # remaining time would describe work that is not happening
                pieces.append("paused")
                return "   ".join(pieces)
            unit = _PHASE_UNITS.get(phase, "file")
            rate = self._phase_rate(completed, now)
            phrase = _rate_text(rate, unit)
            if phrase:
                pieces.append(phrase)
            left = self._phase_eta(completed, total, rate)
            if left:
                pieces.append(left)
        return "   ".join(pieces)

    def _bar_meta_text(self: Any, phase: str, completed: int, total: int) -> str:
        """The progress panel's under-bar line: counts, rate, estimate."""
        pieces = [f"{completed:,} of {total:,}"]
        if getattr(self, "_scan_paused", False):
            pieces.append("paused")
            return " · ".join(pieces)
        root = getattr(self, "_active_root", None)
        if root and phase in ("discovery", "probing"):
            name = Path(root).name or str(root)
            pieces.append(f"drive {name}")
        if completed < total:
            if self._stopping:
                pieces.append("stopping")
                return " · ".join(pieces)
            now = time.monotonic()
            unit = _PHASE_UNITS.get(phase, "file")
            rate = self._phase_rate(completed, now)
            phrase = _rate_text(rate, unit)
            if phrase:
                pieces.append(phrase)
            left = self._phase_eta(completed, total, rate)
            if left:
                pieces.append(left)
        return " · ".join(pieces)

    def _refresh_bar_text(self: Any) -> None:
        """Repaint the bar's reading while a phase sits on one unit.

        Progress events arrive when a unit finishes. A 4K fingerprint or a
        shift probe can run for minutes, and without this the reading the last
        fast units produced — "~2 s left" — stays on the bar long after it
        stopped being true. The same arithmetic run against the clock checks
        the phase's largest observed gap and drops the reading once the wait
        exceeds it, so the bar admits the stall instead of freezing.
        """
        counts = self._bar_counts
        if counts is None:
            return
        phase, completed, total = counts
        if completed >= total:
            return
        self.progress_bar.setFormat(f"{self._bar_text(phase, completed, total)}   %p%")
        if getattr(self, "progress_meta_label", None) is not None:
            self.progress_meta_label.setText(self._bar_meta_text(phase, completed, total))

    def _update_current_file(self: Any, event: ProgressEvent) -> None:
        """Name the file — or both files of a pair — the phase is on right now.

        Names only. On this line a path elides to "…\\clip.mp4", so the folders
        are what the reader loses while the name is what the reader wants; the
        whole path is the tooltip, and the scan log's per-file rows keep it
        too. A pair names both halves, because a comparison is about two files
        and "a.mp4  vs" leaves the obvious question open.
        """
        if not event.current_path:
            return
        names = [Path(event.current_path).name]
        if event.peer_path:
            names.append(Path(event.peer_path).name)
        text = "  vs  ".join(names)
        if text == self._current_file_text:
            return
        now = time.monotonic()
        if now - self._current_file_at < _CURRENT_NAME_SECONDS:
            return
        self._current_file_text = text
        self._current_file_at = now
        self.current_file_label.setText(text)
        # setText above sets the tooltip to the name; the path is what the
        # tooltip is for
        self.current_file_label.setToolTip(
            "\n".join(p for p in (event.current_path, event.peer_path) if p)
        )

    def _clear_current_file(self: Any) -> None:
        """Blank the name line: nothing runs, or the phase names no files."""
        self._current_file_text = ""
        self._current_file_at = 0.0
        label = getattr(self, "current_file_label", None)
        if label is None:
            return
        label.setText("")
        label.setToolTip("")

    def _phase_rate(self: Any, completed: int, now: float) -> float:
        """Units per second over the whole phase, up to its last counter move.

        The average from the phase's first event to its last counter move, not
        a trailing window: a unit here can take minutes, and a window shorter
        than the unit measures it as "one per window" right after it finishes,
        then falls to zero while the next one runs. Stopping the average at
        the last move also keeps a worker pool's bursts out of it: four files
        finishing together is still four files over the time they took, not a
        four-file spike. The baseline is the count at the first event, because
        the counter opens at the cache's answer — the files the cache answered
        before the phase began are not speed.

        A counter that has stood still for longer than the phase's own largest
        observed gap can explain returns 0, which drops the rate and the
        estimate until work resumes; the average would otherwise keep
        promising a finish from a stalled phase.
        """
        state = self._phase_log
        if state is None:
            return 0.0
        if completed > state["last_progress_count"]:
            gap = now - state["last_progress_at"]
            state["max_interval"] = max(state["max_interval"], gap)
            state["last_progress_at"] = now
            state["last_progress_count"] = completed
        if _phase_stalled(state, now):
            return 0.0
        done = completed - state["start_done"]
        span = state["last_progress_at"] - state["started"]
        if done <= 0 or span <= 0:
            return 0.0
        return float(done / max(0.001, span))

    def _phase_eta(self: Any, completed: int, total: int, rate: float) -> str:
        """Roughly how long the rest of this phase needs, or "" when the number
        would be a guess wearing a unit.

        Silent twice: while the measured span is shorter than
        ``_ETA_MIN_SECONDS``, and when there is no rate to divide by — the
        same condition that leaves the rate off the bar. It deliberately never
        estimates the whole scan: the phase weights behind the percentage are
        typical shares, not measurements, so a stage that skipped most of its
        work (a warm fingerprint cache, a shift-test queue an earlier scan
        drained) would turn a total estimate into a figure wrong by hours,
        while the phase's own remaining work is measured directly.
        """
        state = self._phase_log
        if state is None or rate <= 0.0 or completed >= total:
            return ""
        if state["last_progress_at"] - state["started"] < _ETA_MIN_SECONDS:
            return ""
        if rate * 60.0 < _MIN_RATE_PER_MINUTE:
            return ""
        return _eta_text((total - completed) / rate)

    def _log_progress_row(self: Any, event: ProgressEvent) -> None:
        """Decide what this event contributes to the scan log.

        One row per file is what buried the log: on a 6,000-file library it
        produced tens of thousands of lines and the block cap threw away
        the phase headers that gave them meaning. The rows survive the cap
        now and each one is drawn as its phase's detail, so they are shown
        by default and the Files box hides them when they get too many.
        Nothing else is written while a phase runs — the count and rate are
        the progress bar's job, the phase banner says what is running, and
        its result row says how it went.
        """
        state = self._phase_log
        if state is not None:
            state["done"] = event.completed_count
        prefix = _phase_column(event.phase)
        if event.current_path:
            text = event.current_path
            if event.peer_path:
                # "Comparing videos  A" left the obvious question open —
                # with what? A pair is the unit of work here, so both
                # halves of it are named
                text = f"{text}  vs  {event.peer_path}"
            self._log(prefix + text, level="detail", path=event.current_path, stage=event.phase)
        if state is None or event.phase in _LOG_SKIP_PHASES:
            return
        if not event.total_count and event.message:
            # No counter to report — the message is the whole story
            # ("Scanning root: P:\\Videos", "Processed 6,449 files …")
            self._log(prefix + event.message, stage=event.phase)

    def _on_scan_finished(self: Any, result: dict) -> None:
        if self._closing:
            return
        if getattr(self, "_scan_paused_at", None) is not None:
            self._resume_scan_clock(time.monotonic())
        self._scan_active = False
        # Cancel/error paths emit no 'completed' event — without this the
        # timer keeps ticking and the creep fabricates progress past the
        # point where the scan actually died
        if hasattr(self, "_progress_timer"):
            self._progress_timer.stop()
        self._bar_counts = None
        # However the scan ended — finished, stopped, failed — there is no
        # longer a stop in flight, and the CTA goes back to being the CTA
        self._stopping = False
        self.scan_button.setText("▶  Scan")
        self.scan_button.setToolTip("")
        self._refresh_video_tools(adopt=False)
        self._sync_scan_controls()
        self._close_phase_log()
        # Reload before summarising: the summary counts the pairs the review
        # will show (dismissed ones never get there), and whether each one
        # already has a decision — neither is knowable before the reload
        self.reload_data(defer=True)
        self._log_scan_summary(result)
        # The scan renders the complete first Results page before the page is
        # opened. Results is disabled while that batch runs, so no card can
        # ever appear with its sheet still drawing; the bottom panel carries
        # the progress on whichever tab is open, so the view stays put instead
        # of jumping from the scan log to the Scan tab. Later pages are
        # prepared before they are appended too.
        completed = result.get("status") == ScanStatus.COMPLETED.value
        self._preview_paths = set()
        if completed:
            self._cancel_page_gate()
            # Older warm-ups and paging prefetches belong to the review that
            # is being replaced; the preview gate measures only this page.
            self.sheet_loader.cancel_pending()
            self._preview_paths = self._prefetch_result_sheets()
        self._preview_total = len(self._preview_paths)
        self._rendering_previews = self._preview_total > 0
        if self._rendering_previews:
            self._chime_when_previews_done = completed
            self._log(f"Preview: rendering {self._preview_total} contact sheets")
            self._set_results_tab_enabled(False)
            self._progress_panel.show()
            self._status_strip.hide()
            self.scan_now_button.setEnabled(False)
            if getattr(self, "pause_button", None) is not None:
                self.pause_button.setEnabled(False)
            self.progress_phase_label.setText("Rendering previews")
            self.progress_meta_label.setText(f"{self._preview_total:,} contact sheets")
            self.progress_percent_label.setText("0%")
            self.scan_button.setText("■ Stop")
            self.scan_button.setToolTip("Skip the remaining previews")
            self.progress_bar.setMaximum(self._preview_total)
            self.progress_bar.setValue(0)
            self.progress_bar.setFormat("rendering previews %v/%m")
        else:
            self._chime_when_previews_done = False
            self._set_progress_idle()
            self._previews_ready_for_review = True
            self._set_results_tab_enabled(True)
            self.tabs.setCurrentWidget(self._result_container)
            if completed:
                self._play_scan_complete_chime()
        self._apply_pending_appearance()

    def _log_scan_summary(self: Any, result: dict) -> None:
        """Say what the scan did, in the words a user of the app would use.

        Four questions, in the order people ask them: did it finish, what
        was scanned, how much is left for me to review, did anything go
        wrong. Two of those used to be answered with the matcher's own
        tally — "837 possible duplicates" counted pairs the reviewer had
        already decided, and "8,876 of 9,723 pairs turned out not to match"
        answered a question nobody asked. The pair counts come from the
        review's own list now — decisions and the view's filters included —
        and the machinery the table used to print (cache hits, hashes,
        signatures, rejections) sits in one details block for whoever is
        diagnosing rather than reviewing.
        """

        def num(key: str) -> int:
            return int(result.get(key) or 0)

        started = getattr(self, "_scan_started", 0.0)
        verb = {
            ScanStatus.COMPLETED.value: "finished",
            ScanStatus.INTERRUPTED.value: "stopped",
            ScanStatus.FAILED.value: "failed",
        }.get(str(result.get("status") or ""), "ended")
        headline = f"Scan {verb}"
        if started:
            headline += f" in {_duration(time.monotonic() - started)}"
        # Phase styling: the end of a long scan has to be as findable as its
        # beginning, and the summary used to be unformatted text in the noise
        self._log(headline, level="heading", stage="scan")

        checked, missing = num("total_files"), num("missing_files")
        if checked:
            # "Missing" is a file the database knows that is not on disk any
            # more, so a zero is the normal case and says nothing
            tail = f", {missing:,} not found on disk" if missing else ""
            self._log(f"{_count(checked, 'video')} checked{tail}", level="summary", stage="scan")

        pairs = getattr(self, "all_pairs", [])
        # The log and the Result tab count the same list: the length
        # slider gates the next scan, so it no longer hides rows here.
        undecided = [c for c in pairs if not self._pair_decided(c)]
        decided = sum(1 for c in pairs if self._pair_decided(c))
        found = self._pair_class_sentence(pairs)
        parts = self._pair_class_parts(undecided)
        if len(parts) == 1:
            # "23 pairs left to review: 23 possible duplicates" said it twice
            self._log(f"{parts[0]} left to review", level="summary", stage="scan")
        elif parts:
            self._log(
                f"{_count(len(undecided), 'pair')} left to review: {_join_and(parts)}",
                level="summary",
                stage="scan",
            )
        elif pairs:
            self._log("Every pair has a decision", level="summary", stage="scan")
        elif num("exact_pairs") or num("very_likely") or num("possible"):
            # Everything this scan matched was dismissed earlier
            self._log("No pairs left to review", level="summary", stage="scan")
        else:
            self._log("No duplicates found", level="summary", stage="scan")

        # The errors come straight after their count: five detail rows in
        # between made "6 errors" read as a label for the details block
        errors = result.get("errors") or []
        self._log(
            _count(len(errors), "error") if errors else "No errors", level="summary", stage="scan"
        )
        for message in errors or []:
            self._log(
                f"  {message}",
                level="error",
                path=_path_in(message),
                stage=_stage_for_message(message),
            )

        # Everything the old table said, for diagnosing a scan that behaved
        # oddly — behind the Files box, like the per-file rows
        if checked:
            self._log(
                f"  files: {checked:,} found, {num('present_files'):,} present, "
                f"{missing:,} missing",
                level="detail",
                stage="scan",
            )
        self._log(
            f"  reused: {num('cache_hits'):,} probes, {num('hash_cache_hits'):,} hashes, "
            f"{num('signature_cache_hits'):,} signatures, "
            f"{num('fingerprint_cache_hits'):,} fingerprints, "
            f"{num('comparison_cache_hits'):,} pair verdicts",
            level="detail",
            stage="scan",
        )
        self._log(
            f"  computed: {num('files_hashed'):,} hashed, {num('files_signed'):,} signed, "
            f"{num('files_fingerprinted'):,} fingerprinted, "
            f"{num('files_head_bagged'):,} video starts matched",
            level="detail",
            stage="scan",
        )
        if pairs or found:
            self._log(
                f"  matches: {found or 'none'} ({decided:,} already decided)",
                level="detail",
                stage="scan",
            )
        self._log(
            f"  pairs: {num('candidate_pairs'):,} candidates, {num('comparisons'):,} compared, "
            f"{num('rejected'):,} rejected",
            level="detail",
            stage="scan",
        )
        # The gate runs before any pair is compared, so its count is missing
        # from every other number here: without this line a scan that skipped
        # half the index's proposals looks like a scan that found less.
        pruned = num("duration_pruned")
        if pruned:
            pct = self.config.matching.min_duration_ratio * 100
            self._log(
                f"  gate: {pruned:,} candidate pairs skipped before comparison "
                f"(shorter copy under {pct:.0f}% of the longer one)",
                level="detail",
                stage="scan",
            )
        # The offset probe is the only phase that decodes 180s from *both*
        # files of a pair, so its line says how much of the candidate set was
        # tested. Pairs an earlier scan already judged are named apart from the
        # ones tested now: "10 of 12" alone cannot tell progress from a repeat.
        probes = num("offset_probes")
        cached = num("offset_probes_cached")
        if probes or cached:
            hits = num("offset_probe_hits")
            rechecked = num("offset_probes_reconfirmed")
            candidates = num("offset_probes_candidates") or probes + cached
            known = f" ({cached:,} already known)" if cached else ""
            again = f", {rechecked:,} known shifts re-checked" if rechecked else ""
            self._log(
                f"  probe: {probes:,} of {candidates:,} candidate pairs tested{known}{again}, "
                f"{hits:,} found a shift",
                level="detail",
                stage="scan",
            )

    def _on_pending_changed(self: Any, n: int) -> None:
        if self._closing:
            return
        total = getattr(self, "_preview_total", 0)
        if not total:
            return
        tracked: set[str] = getattr(self, "_preview_paths", set())
        if tracked:
            # Count only the sheets this preview phase queued; a stale
            # completion from an earlier warm-up must not move this bar.
            remaining = len(tracked & self.sheet_loader.pending.keys())
            done = total - remaining
        else:
            done = total - n
        if done < total:
            self.progress_bar.setValue(done)
            if getattr(self, "progress_percent_label", None) is not None:
                self.progress_percent_label.setText(f"{done / total * 100:.0f}%")
                self.progress_meta_label.setText(f"{done:,} of {total:,} contact sheets")
        else:
            self._preview_total = 0
            self._preview_paths = set()
            self._rendering_previews = False
            self._previews_ready_for_review = True
            self.scan_button.setText("■ Stop")
            self.scan_button.setToolTip("")
            self._set_progress_idle()
            # Everything is really done now — previews included
            self._set_results_tab_enabled(True)
            self.tabs.setCurrentWidget(self._result_container)
            if getattr(self, "_chime_when_previews_done", False):
                self._chime_when_previews_done = False
                self._play_scan_complete_chime()
            self._apply_pending_appearance()

    def _play_scan_complete_chime(self: Any) -> None:
        """Sound the end of a completed run; a hidden window is headless."""
        if not self.isVisible():
            return
        play_scan_complete(_resource_path("resources", "sounds", "scan-complete.wav"))
