"""Scan log records, progress wording, and the read-only log widget."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any, override

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QPlainTextEdit

from akin_video_finder.gui import theme as ui_theme
from akin_video_finder.gui.formatting import _SPACE_RUN, _ui_color


def _level_color(level: str) -> str:
    """Text colour for a log level, resolved to one concrete value.

    ``_LOG_STYLES`` uses ``None`` for "leave the palette alone", which is
    what most levels want — the row is then built without a colour at all.
    The branch that does need a colour has to turn that ``None`` into
    something, so this falls back to the default text colour.
    """
    light, dark = _LOG_STYLES[level][:2]
    default_light, default_dark = _LOG_MESSAGE_COLORS["text"]
    return _ui_color(light or default_light, dark or default_dark)


def _rate_quantity(value: float, unit: str, suffix: str) -> str:
    """A quantity with its unit, pluralised: "45 files/s", "1 pair/min"."""
    shown = f"{value:,.0f}" if value >= 10 else f"{value:.1f}".removesuffix(".0")
    return f"{shown} {unit if shown == '1' else unit + 's'}{suffix}"


def _rate_phrase(rate: float, unit: str) -> str:
    """A rate with its unit, in the unit that reads best.

    A fast phase reads per second — "45 files/s", "38,955 pairs/s". A slow
    one reads per minute, because "0.1 pairs/s" is a fraction you have to
    convert before you can tell whether it is moving or stuck, while "6
    pairs/min" is the same number and says six copies a minute.
    """
    if rate >= 1.0:
        return _rate_quantity(rate, unit, "/s")
    return _rate_quantity(rate * 60.0, unit, "/min")


def _rate_text(rate: float, unit: str) -> str:
    """The rate phrase, or "" when it would read as "0 units/min".

    A stage slower than one unit every twenty minutes gets no rate at all:
    a zero in the progress bar reads as a scan that has stopped, when what
    it means is that this phase is slow.
    """
    return _rate_phrase(rate, unit) if rate * 60.0 >= _MIN_RATE_PER_MINUTE else ""


def _eta_text(seconds: float) -> str:
    """The rest of a phase, roughly: "~38 s left", "~1 h 33 min left".

    Coarse on purpose. It comes from the same average rate as the bar, over
    work whose cost per unit moves by an order of magnitude — a cached
    fingerprint against a cold one, a pair of adjacent checksums against a
    pair that needs a decode — so a to-the-second figure would be wrong and
    would jitter on every event. Minutes and hours are the units a person
    plans a scan with, and a number that only moves when the work really
    changed its pace is worth more than one that moves constantly.
    """
    if seconds < 45:
        return f"~{max(1, round(seconds))} s left"
    minutes = seconds / 60
    if minutes < 90:
        return f"~{round(minutes)} min left"
    hours = minutes / 60
    if hours < 36:
        whole = int(hours)
        rest = round(minutes - whole * 60)
        if rest == 60:  # 1.999 h would read "~1 h 60 min left"
            whole, rest = whole + 1, 0
        return f"~{whole} h left" if rest == 0 else f"~{whole} h {rest} min left"
    return f"~{round(hours / 24)} days left"


def _phase_stalled(state: dict[str, Any], now: float) -> bool:
    """Has the phase's counter stood still longer than its pace can explain?

    ``max_interval`` is the largest gap seen between counter moves, not the
    last one: a worker pool finishes files in bursts, so the gap inside a
    burst is near zero while the gap between bursts is the real wait. A fast
    phase therefore falls silent after ten seconds, while a phase made of
    five-minute units is allowed ten minutes before the rate and the estimate
    are withdrawn.
    """
    idle = now - state["last_progress_at"]
    return bool(
        idle > max(_STALL_MIN_SECONDS, _STALL_INTERVAL_FACTOR * float(state["max_interval"]))
    )


# ----- scan log ---------------------------------------------------------
#
# The log used to be raw text: one line per progress event, everything the
# same dim colour, capped at 5,000 blocks. A 6,000-file scan emits tens of
# thousands of per-file lines, so the cap silently ate the *start* of the
# log — the phase headers and early milestones — leaving a wall of paths
# with no shape. Records are now kept intact and rendered through filters —
# all of them by default; unticking Files drops the per-file rows when the
# wall of paths is more than you want.

_LOG_STAMP_FORMAT = "%H:%M:%S.%f"  # trimmed to milliseconds on insert
_LOG_EMPTY_TEXT = "Nothing logged yet — run a scan to start."
_LOG_FILTER_EMPTY_TEXT = "No log lines match the current filter."
_LOG_GAP = "  "  # between the timestamp and the line, in the copied text
_LOG_PHASE_WIDTH = 22  # one past "Confirming lookalikes" — the longest label
# Shown by default — the timeline gives each one the rail mark and the
# highlighted path of its phase. 50,000 covers a couple of full scans before
# the oldest rows start dropping.
_SCAN_LOG_MAX_RECORDS = 50_000
# Rows the widget renders. Qt's block cap drops the oldest blocks, so this
# is what the footer has to own up to; 20,000 covers a couple of long scans
_SCAN_LOG_MAX_ROWS = 20_000
# The rate is the phase's average from its first event to its last counter
# move, not a trailing window. A unit here can take minutes — a 4K
# fingerprint, a shift probe — and a ten-second window measured one such unit
# as "one per ten seconds" right after it finished, then fell to zero while
# the next one ran: the remaining time swung by a factor of four on the
# reference library. Stopping at the last move also keeps a worker pool's
# bursts out of the denominator, so four files finishing together is four
# files over the time they took, not a four-file spike. The baseline is the
# first event's count, because the counter opens at the cache's answer —
# 2,004 of 2,013 fingerprints were already on disk — and that head start is
# not speed.
_STALL_MIN_SECONDS = 10.0
# A phase whose counter has not moved for this many of the largest gaps seen
# between its counter moves is stalled. The average rate would otherwise keep
# promising a finish from work that is not happening; the rate and the
# estimate drop out until it moves. The largest gap, not the last one, is
# what a worker pool's burst pattern needs: files that finish together leave
# near-zero gaps inside the burst and the real wait between bursts.
_STALL_INTERVAL_FACTOR = 2.0
# Below one unit every twenty minutes the per-minute reading would round to
# "0 units/min", which reads as a stuck scan rather than a slow one
_MIN_RATE_PER_MINUTE = 0.05
# The remaining-time reading waits for this much measured work. One event's
# average is noise — the first pair of a phase can be a 40 ms checksum or a
# nine-second decode — and an estimate that swings from "~2 s left" to
# "~4 h left" inside a second is worse than no estimate
_ETA_MIN_SECONDS = 3.0
# How often the bar's file name may change. A fast phase emits one event per
# file — 200 a second while fingerprinting — and a name repainted at that rate
# is an unreadable blur that costs a repaint each time. A sixth of a second
# changes faster than a name can be read and slowly enough to stay cheap
_CURRENT_NAME_SECONDS = 0.15
# How often the bar's reading is recomputed while a phase sits on one unit.
# Progress events arrive when a unit finishes; a 4K fingerprint or a shift
# probe can run for minutes, and the reading has to age with the clock rather
# than freeze at the last fast units' "~2 s left"
_BAR_REFRESH_SECONDS = 0.5
# Pseudo-phases: real progress events, but nothing worth a header row
_LOG_SKIP_PHASES = frozenset({"initialization", "completed"})
# What the scanner calls each phase, in the words the log shows. The names
# in the events are the pipeline's own vocabulary — signing, fingerprinting,
# blocking — which describe the machinery rather than what it is doing; a
# user reading the log watches videos being found, read and compared.
_PHASE_LABELS: dict[str, str] = {
    "discovery": "Finding videos",
    "probing": "Reading details",
    "hashing": "Finding exact copies",
    "signing": "Reading video frames",
    "headbag": "Matching video starts",
    "blocking": "Finding lookalikes",
    "verifying": "Confirming lookalikes",
    "offset": "Checking for shifted copies",
    "fingerprinting": "Reading more frames",
    "audio": "Comparing audio",
    "comparing": "Comparing videos",
}


def _phase_label(phase: str) -> str:
    """A phase's name for humans; unknown phases keep a tidied raw name."""
    return _PHASE_LABELS.get(phase, phase.replace("_", " ").capitalize())


def _phase_column(phase: str) -> str:
    """The phase label padded to the result column.

    A label longer than the column keeps its own length and gains one space:
    "Checking for shifted copies" is four characters past
    ``_LOG_PHASE_WIDTH``, and without that space its count ran straight into
    it — "Checking for shifted copies40 pairs" is not a sentence anyone can
    read, and the splitter cannot tell the two apart either.
    """
    label = _phase_label(phase)
    padded = f"{label:<{_LOG_PHASE_WIDTH}}"
    return padded if len(label) < _LOG_PHASE_WIDTH else padded + " "


def _bar_message(message: str, root: str | None) -> str:
    """A progress message for the bar, with a root shown by its folder name.

    Discovery is the one message that carries a path, and the bar is where a
    path costs more than it gives: its format string elides, so
    ``P:\\_portable\\_AI\\vids`` arrives without the folders that tell two roots
    apart while the volume survives — and the bar already sits under a scan
    running on known roots. The line below keeps names for the same reason
    (``context/scan-progress.md``). The scan log keeps the whole message: it is
    the record, and its rows carry paths too.

    ``root`` is the structured source of the path, so the message is never
    parsed to find it. A drive root has no folder name to fold to, and folding
    it would leave nothing behind, so the message stays whole.
    """
    root = root or ""
    folder = Path(root).name
    if not folder or folder == root or root not in message:
        return message
    return message.replace(root, folder)


_SCAN_STARTED_ROW = "Scan started"


# What each phase counts, for its "6,449 files in 25.4 s" row
_PHASE_UNITS: dict[str, str] = {
    "discovery": "file",
    "probing": "file",
    "hashing": "file",
    "signing": "file",
    "headbag": "file",
    "fingerprinting": "file",
    "blocking": "pair",
    "verifying": "pair",
    "offset": "pair",
    "comparing": "pair",
    "audio": "window",
}
# Colour and weight per level: (light theme, dark theme, bold). None keeps
# the palette's own text colour, so ordinary lines match the rest of the UI.
_LOG_STYLES: dict[str, tuple[str | None, str | None, bool]] = {
    "detail": (*ui_theme.TOKENS["log_detail"], False),
    "info": (None, None, False),
    # The banner is bold but not blue: the rail's node carries the stage, and
    # a second colour beside it put two colours on the row that says the least.
    # warn and error keep theirs — there the colour is the message.
    "heading": (None, None, True),
    "phase": (None, None, False),
    "summary": (None, None, False),
    "warn": (*ui_theme.TOKENS["log_warn"], True),
    "error": (*ui_theme.TOKENS["log_error"], False),
}
_LOG_STAMP_COLOR = ui_theme.TOKENS["log_stamp"]
# The grey the uncoloured rows borrow for their connector and their text.
_LOG_MUTED = ui_theme.TOKENS["log_muted"]
# The event column's leading mark per level: a stage opens with a node and
# everything under it branches off the same line, so a stage reads as a
# branch of the timeline rather than as a run of unrelated lines. A failure
# keeps the branch mark too — the red text is the signal, and a `!` column
# down the page read as a second, competing one. One cell wide in the
# platform's fixed font — the mockup's closing corner "⎿" advances 13 px
# against 8 and shears the column, so "├" stands in.
_LOG_EVENT_MARKS: dict[str, str] = {
    "heading": "●",
    "detail": "├",
    "phase": "├",
    "info": "│",
    "summary": "│",
    "warn": "├",
    "error": "├",
}
# The mark's colour: the accent for a stage's node, the muted grey for every
# branch. A failure's mark is grey like any other — its colour lives in its
# text, where the eye already goes.
_LOG_EVENT_MARK_COLORS: dict[str, tuple[str, str]] = {
    "heading": ui_theme.TOKENS["accent_text"],
    "detail": _LOG_MUTED,
    "phase": _LOG_MUTED,
    "info": _LOG_MUTED,
    "summary": _LOG_MUTED,
    "warn": _LOG_MUTED,
    "error": _LOG_MUTED,
}
# The message column's colours, from the mockup: a path is split into its
# folders, its name and its extension, and a metric is the one green thing
# on the row, so the numbers are what the eye lands on.
_LOG_MESSAGE_COLORS: dict[str, tuple[str, str]] = {
    "text": ui_theme.TOKENS["log_text"],
    "banner": ui_theme.TOKENS["log_banner"],
    "metric": ui_theme.TOKENS["log_metric"],
    "path_dir": ui_theme.TOKENS["log_path_dir"],
    "path_file": ui_theme.TOKENS["log_path_file"],
    "path_ext": ui_theme.TOKENS["log_path_ext"],
}
# The separator a pair's two paths are joined with, so each half can be
# highlighted on its own.
_PAIR_SEPARATOR = "  vs  "
# A string that opens like a path: a drive letter, a UNC share, or a POSIX
# root. Only these get the folder/name/extension tinting — a diagnostic
# line ("files: 6,450 found, …") is not a path and must not be split as one.
_PATH_START = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/)")
# A per-file failure names the stage that produced it. The scan reports its
# failures in the summary, long after the phase's banner has scrolled away,
# so without this the row loses the one fact that says what was running when
# the file failed.
_ERROR_STAGE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("Hash failed for", "hashing"),
    ("Signature failed for", "signing"),
    ("Matching video starts failed for", "headbag"),
    ("Fingerprint failed for", "fingerprinting"),
    ("Audio signature failed for", "audio"),
    ("Audio fingerprint failed for", "audio"),
    ("Missing fingerprint for pair", "comparing"),
)


def _stage_for_message(text: str) -> str | None:
    """The stage a ``<what> failed for <path>`` message came from, if known."""
    stripped = text.lstrip()
    for prefix, stage in _ERROR_STAGE_PREFIXES:
        if stripped.startswith(prefix):
            return stage
    return None


# The column gap as rich text. _LOG_GAP is two spaces for the copied and
# saved text; Qt collapses bare whitespace in HTML, so the rendered columns
# have to survive as entities or every row loses a column of alignment.
_LOG_GAP_HTML = "&nbsp;&nbsp;"


def _log_html(text: str) -> str:
    """Escape for rich text, keeping runs of spaces (the alignment) intact."""
    return _SPACE_RUN.sub(lambda m: "&nbsp;" * len(m.group(0)), escape(text))


def _log_one_path_html(text: str) -> str:
    """One path, split at its last separator and its last dot."""
    cut = max(text.rfind("/"), text.rfind("\\"))
    folder, name = (text[: cut + 1], text[cut + 1 :]) if cut >= 0 else ("", text)
    stem, dot, extension = name.rpartition(".")
    if not dot:
        stem, extension = name, ""
    folder_color = _ui_color(*_LOG_MESSAGE_COLORS["path_dir"])
    file_color = _ui_color(*_LOG_MESSAGE_COLORS["path_file"])
    ext_color = _ui_color(*_LOG_MESSAGE_COLORS["path_ext"])
    return (
        f'<span style="color:{folder_color}">{_log_html(folder)}</span>'
        f'<span style="color:{file_color}">{_log_html(stem)}</span>'
        f'<span style="color:{ext_color}">{_log_html(dot + extension)}</span>'
    )


def _log_path_html(text: str) -> str:
    """A path — or a pair of them — with its parts tinted.

    The folders recede, the file name is the brightest thing on the row and
    the extension sits between, so a row of long paths still shows where
    each one is and what it is called without reading the whole string.
    """
    parts: list[str] = []
    for index, piece in enumerate(text.split(_PAIR_SEPARATOR)):
        if index:
            parts.append(_log_html(_PAIR_SEPARATOR))
        parts.append(_log_one_path_html(piece))
    return "".join(parts)


def _log_header_text() -> str:
    """The column header, laid out in the same character columns as a row."""
    return f"{'TIMESTAMP':<12}{_LOG_GAP}EVENT / FILE PATH"


# A drive letter at the start of a token in a line — "e:\vids", "p:/video".
# Windows writes drive letters in caps, but a scan can find "e:\vids" and
# "E:\vids" for the same volume, and a log that mixes them reads as two
# different disks.
_DRIVE_LETTER = re.compile(r"(?<![0-9A-Za-z])([a-z]):(?=[\\/])")


def _tidy_drive_letters(text: str) -> str:
    """Upper-case the drive letters of the paths named in a line."""
    return _DRIVE_LETTER.sub(lambda m: m.group(1).upper() + ":", text)


@dataclass(frozen=True)
class _LogEntry:
    """One scan-log row: what it says, how it reads, what it points at."""

    stamp: str
    text: str
    level: str = "info"
    path: str | None = None
    # The phase a row belongs to, kept for filtering and for naming the
    # origin of a per-file failure. The rail shows the phase once, so this
    # is metadata now, not a printed column.
    stage: str | None = None


def _event_text(entry: _LogEntry) -> str:
    """The row's text without the phase label the heading already says.

    A phase row is written as "<label>  <count> in <duration>" and a file
    row as "<label>  <path>". The heading above names the phase once, so the
    row drops the repeated label and shows only what it adds.
    """
    prefix = _phase_column(entry.stage) if entry.stage else ""
    if prefix and entry.text.startswith(prefix):
        return entry.text[len(prefix) :].lstrip()
    return entry.text.lstrip()


class _ScanLogView(QPlainTextEdit):
    """Read-only log that reports clicked rows back to the window."""

    row_activated = Signal(int)  # block number of the clicked row

    def __init__(self) -> None:
        super().__init__()
        # A scan log is read as a column: a path that wraps pushes its own
        # timestamp out of line and makes the next row look like part of the
        # previous one. Rows stay one line wide; the log scrolls sideways.
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        # Set by the window: rows naming a file switch to a hand cursor
        self.row_clickable: Callable[[int], bool] = lambda _block: False
        self.viewport().setMouseTracking(True)

    @override
    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            point = event.position().toPoint()
            cursor = self.cursorForPosition(point)
            block_rect = self.blockBoundingGeometry(cursor.block()).translated(self.contentOffset())
            # A click below the last row lands on the nearest block too;
            # only a point inside the row it names opens anything
            if block_rect.contains(point):
                self.row_activated.emit(cursor.blockNumber())
        super().mousePressEvent(event)

    @override
    def keyPressEvent(self, event: Any) -> None:
        # The arrow keys already move the cursor from row to row; Enter
        # opens the row it sits on, so the reveal is not mouse-only.
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.row_activated.emit(self.textCursor().blockNumber())
            event.accept()
            return
        super().keyPressEvent(event)

    @override
    def mouseMoveEvent(self, event: Any) -> None:
        point = event.position().toPoint()
        clickable = self.row_clickable(self.cursorForPosition(point).blockNumber())
        self.viewport().setCursor(
            Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.IBeamCursor
        )
        super().mouseMoveEvent(event)


# Scan phases mapped to a share of the overall progress bar, roughly
# proportional to the time each typically takes (dense fingerprint
# extraction dominates a cold scan). Unknown phases hold the bar.
_PHASE_WEIGHTS: dict[str, int] = {
    "initialization": 1,
    "discovery": 4,
    "probing": 10,
    "hashing": 8,
    "signing": 20,
    "blocking": 2,
    "verifying": 5,
    "offset": 3,
    "fingerprinting": 32,
    "audio": 5,
    "comparing": 10,
}
_PHASE_STARTS: dict[str, int] = {
    phase: sum(list(_PHASE_WEIGHTS.values())[:i]) for i, phase in enumerate(_PHASE_WEIGHTS)
}
