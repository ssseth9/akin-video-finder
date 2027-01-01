"""Background contact-sheet renderer for the review cards."""

import logging
import queue
import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal

from akin_video_finder.reporting.sheets import generate_contact_sheet, sheet_name

logger = logging.getLogger(__name__)


class SheetLoader(QObject):
    """Background contact-sheet renderer; emits file_id + sheet path.

    Renders run on **one** worker thread at a time. Concurrent renders used
    to deadlock inside the subprocess machinery — several Python threads were
    finalizing ``Popen`` objects at once and the stacks were parked in
    ``CloseHandle`` — so a preview session could sit silent for minutes with
    every worker blocked. One renderer keeps the ``Popen`` lifecycle on a
    single thread; a watchdog still bounds a stuck render, and replaces the
    worker instead of leaving the queue dead behind it.

    Workers never touch Qt: results go onto a ``queue.Queue`` that a timer on
    the GUI thread drains. That is what keeps a late render from emitting
    into a window that no longer exists.
    """

    sheet_ready = Signal(int, str)  # file_id, absolute sheet path
    sheet_failed = Signal(int)  # file_id — show a placeholder instead
    pending_changed = Signal(int)  # live queue depth for the status bar

    _RENDER_DEADLINE_S = 90.0

    def __init__(self, sheets_dir: Path, ffmpeg_path: str, workers: int = 4) -> None:
        super().__init__()
        self.sheets_dir = sheets_dir
        self.ffmpeg_path = ffmpeg_path
        # Priority queue instead of a FIFO pool — the most recently
        # requested (currently on-screen) card renders first, and
        # workers skip entries the watchdog already expired
        self._sheet_queue: queue.PriorityQueue = queue.PriorityQueue()
        self._sheet_seq = 0
        # ``workers`` still records whether the caller wants rendering at
        # all (tests pass 0 to drive the queue by hand); more than one
        # renderer is not allowed, see the class docstring
        self._max_workers = 1 if workers else 0
        self._worker: threading.Thread | None = None
        self._worker_gen = 0
        self._stopping = False
        self._results: queue.Queue[tuple] = queue.Queue()
        # Failures carry a retry budget, not a permanent blacklist —
        # RSS kills and timeouts are usually transient (contention on
        # busy scans), so a healthy file must recover on a later request.
        # (attempts, last-failure-monotonic); the cap decays so a file
        # that keeps failing doesn't stay suppressed forever
        self.failed: dict[Path, tuple[int, float]] = {}
        self._max_attempts = 3
        self._fail_cooldown_s = 300.0
        # In-flight + queued jobs: (file_id, deadline, seq, priority).
        # deadline is None while queued — it starts when a worker pulls
        # the job, so a long warm-up queue can't expire jobs that never
        # got a worker slot. The watchdog resolves any in-flight job
        # that stays pending too long so no card is stuck forever
        self.pending: dict[Path, tuple[int, float | None, int, int]] = {}
        self.watchdog = QTimer(self)
        self.watchdog.timeout.connect(self._expire_pending)
        self.watchdog.start(15_000)
        self._pump = QTimer(self)
        self._pump.timeout.connect(self._drain_results)
        self._pump.start(100)
        sheets_dir.mkdir(parents=True, exist_ok=True)
        # The render thread starts on the first request — a window that
        # never shows a card should not keep one parked on a queue

    def cached_sheet(self, file_row: dict[str, Any]) -> str | None:
        """Path of this file's sheet if it is already rendered on disk."""
        sheet_path = self.sheets_dir / sheet_name(file_row)
        return str(sheet_path) if sheet_path.exists() else None

    def cancel_pending(self) -> None:
        """Drop queued jobs and stale-mark the queue without stopping workers."""
        self.pending.clear()
        while True:
            try:
                self._sheet_queue.get_nowait()
            except queue.Empty:
                break
        self.pending_changed.emit(0)

    def set_ffmpeg_path(self, ffmpeg_path: str) -> None:
        """Use a repaired FFmpeg path and let failed sheets retry at once."""
        self.ffmpeg_path = ffmpeg_path
        self.failed.clear()

    def request(self, file_row: dict[str, Any], duration_s: float, *, priority: int = 0) -> None:
        """Queue a contact-sheet render.

        priority: 0 = interactive (on-screen cards), 1 = prefetch
        (upcoming compare pairs), 2 = background warm-up. Higher-
        priority jobs run first; a higher-priority request supersedes
        the same sheet's queued job.
        """
        sheet_path = self.sheets_dir / sheet_name(file_row)
        logger.debug(
            f"sheet request {file_row['original_path']} "
            f"(cached={sheet_path.exists()} pending={sheet_path in self.pending})"
        )
        if sheet_path.exists():
            self.sheet_ready.emit(file_row["id"], str(sheet_path))
            return
        attempts, last_fail = self.failed.get(sheet_path, (0, 0.0))
        if attempts >= self._max_attempts and time.monotonic() - last_fail < self._fail_cooldown_s:
            self.sheet_failed.emit(file_row["id"])
            return
        if file_row.get("presence") != "present":
            # Recorded as missing — no render possible, but don't spend
            # retry budget: after a restore the file is present again and
            # the next request must be allowed to render
            self.sheet_failed.emit(file_row["id"])
            return
        entry = self.pending.get(sheet_path)
        if entry is not None:
            _fid, deadline, _seq, old_prio = entry
            if deadline is not None or priority >= old_prio:
                # In flight, or already queued at same/higher priority —
                # background tiers never re-prioritize each other
                return
        # Otherwise a higher-priority request supersedes a queued job:
        # the new seq marks the old queue entry stale, so a card the
        # user is looking at jumps the whole warm-up backlog
        self._sheet_seq += 1
        seq = self._sheet_seq
        # The seq is a generation token: only the job that owns the
        # pending entry may resolve it, so an expired-then-requeued
        # render can't clobber its successor's entry or preview
        self.pending[sheet_path] = (file_row["id"], None, seq, priority)
        self.pending_changed.emit(len(self.pending))
        # Tier ordering: interactive pops newest-first (latest card the
        # user looked at wins); background tiers FIFO so warm-up renders
        # in review order, not bottom-up
        tie = -seq if priority == 0 else seq
        self._sheet_queue.put((priority, tie, seq, file_row, duration_s, sheet_path))
        self._ensure_worker()

    def _ensure_worker(self) -> None:
        """Start the render thread if it is missing or was replaced.

        A worker that is merely slow is left alone; the watchdog is what
        decides a worker is stuck and bumps ``_worker_gen`` so the old
        thread exits after its render returns instead of pulling the queue.
        """
        if self._stopping or not self._max_workers:
            return
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker_gen += 1
        thread = threading.Thread(target=self._sheet_worker, args=(self._worker_gen,), daemon=True)
        thread.start()
        self._worker = thread

    def _sheet_worker(self, generation: int) -> None:
        while not self._stopping and generation == self._worker_gen:
            job = self._sheet_queue.get()
            _prio, _tie, seq, file_row, duration_s, sheet_path = job
            if self._stopping or generation != self._worker_gen:
                # Replaced or shutting down: hand the job to whoever is
                # current rather than rendering from a retired thread
                if not self._stopping:
                    self._sheet_queue.put(job)
                return
            logger.debug(
                f"worker pulled {sheet_path.name} "
                f"(queued={self._sheet_queue.qsize()} pending={len(self.pending)})"
            )
            entry = self.pending.get(sheet_path)
            # Stale — already rendered, expired by the watchdog, or
            # superseded by a newer job for the same path
            if entry is None or entry[2] != seq:
                continue
            if sheet_path.exists():
                # A cancelled in-flight job may have just produced this sheet;
                # resolve the new request without rendering the same file twice.
                self.pending.pop(sheet_path, None)
                self._results.put(("resolved", file_row["id"], str(sheet_path), True, True))
                self._results.put(("pending", len(self.pending)))
                continue
            # Deadline starts now that the job has a worker — queued
            # time doesn't count against the render budget
            self.pending[sheet_path] = (
                entry[0],
                time.monotonic() + self._RENDER_DEADLINE_S,
                seq,
                entry[3],
            )
            self._render(file_row, duration_s, sheet_path, seq)

    def _render(
        self,
        file_row: dict[str, Any],
        duration_s: float,
        sheet_path: Path,
        seq: int,
    ) -> None:
        t0 = time.monotonic()
        src = Path(file_row["original_path"])
        # Check the drive anchor first — an unavailable volume fails
        # instantly instead of blocking the worker on a dead-mount stat
        if not Path(src.anchor).exists() or not src.is_file():
            ok = False
        else:
            try:
                ok = generate_contact_sheet(
                    Path(file_row["original_path"]),
                    duration_s,
                    sheet_path,
                    ffmpeg_path=self.ffmpeg_path,
                    # Healthy files render in ~1-3s, but a 4-tile batch
                    # on 2160p x265 legitimately needs ~30-40s — 15s
                    # timed out healthy warm-up sheets and made cards
                    # retry on view. Dead inputs fail fast on decode
                    # errors, so the cap only ever bounds true hangs
                    timeout_seconds=60,
                )
            except Exception:
                # Always resolve the card, even if the renderer itself blew up
                logger.exception(f"Contact sheet render crashed for {file_row['original_path']}")
                ok = False
        logger.info(
            f"sheet {'ok' if ok else 'FAILED'} {time.monotonic() - t0:.1f}s "
            f"{file_row['original_path']}"
        )
        entry = self.pending.get(sheet_path)
        live = entry is not None and entry[2] == seq
        if live:
            # Resolve on the worker so a re-request cannot queue behind a
            # job whose result is still waiting for the GUI pump
            self.pending.pop(sheet_path, None)
        # Qt is not touched from here: the pump emits on the GUI thread
        self._results.put(("resolved", file_row["id"], str(sheet_path), ok, live))
        if live:
            self._results.put(("pending", len(self.pending)))

    def _drain_results(self) -> None:
        """Emit render results on the GUI thread, one pump tick at a time."""
        while True:
            try:
                message = self._results.get_nowait()
            except queue.Empty:
                return
            if self._stopping:
                continue
            if message[0] == "pending":
                self.pending_changed.emit(message[1])
                continue
            _kind, file_id, sheet_path, ok, live = message
            if ok:
                self.sheet_ready.emit(file_id, sheet_path)
                continue
            if not live:
                # A superseded failure must not overwrite what the newer job
                # produces; a superseded success above is still a valid sheet
                continue
            path = Path(sheet_path)
            attempts, _last = self.failed.get(path, (0, 0.0))
            self.failed[path] = (attempts + 1, time.monotonic())
            self.sheet_failed.emit(file_id)

    def _expire_pending(self) -> None:
        if self._stopping:
            return
        now = time.monotonic()
        stalled = False
        for path, (file_id, deadline, _seq, _prio) in list(self.pending.items()):
            if deadline is not None and now >= deadline:
                self.pending.pop(path, None)
                # Expiry means the queue was too slow, not that the file
                # is bad — the next request retries instead of the path
                # being blacklisted for the session
                logger.warning(
                    f"Contact sheet render exceeded {self._RENDER_DEADLINE_S:.0f}s "
                    f"for file id {file_id}"
                )
                self.sheet_failed.emit(file_id)
                stalled = True
        if stalled:
            # The thread is probably parked in the subprocess machinery.
            # It cannot be cancelled, but it can be retired: dropping the
            # handle lets ``_ensure_worker`` bump the generation, which is
            # what makes the old thread exit instead of pulling the queue
            logger.warning("Contact sheet worker stalled — starting a replacement")
            self._worker = None
            self._ensure_worker()
        self.pending_changed.emit(len(self.pending))

    def shutdown(self) -> None:
        """Stop emitting and drop queued work without touching Qt threads.

        Called from ``closeEvent``. The render thread is a daemon and may
        still be inside a subprocess call; it checks ``_stopping`` at the
        top of its loop and after the render, so it exits without emitting.
        """
        self._stopping = True
        self._pump.stop()
        self.watchdog.stop()
        self.pending.clear()
        self._results = queue.Queue()
        while True:
            try:
                self._sheet_queue.get_nowait()
            except queue.Empty:
                break
