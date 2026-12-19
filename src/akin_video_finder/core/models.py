"""Core domain models for Akin Video Finder."""

import contextlib
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum


class ScanStatus(StrEnum):
    """Status of a scan run."""

    RUNNING = "running"
    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    FAILED = "failed"


class RootAvailability(StrEnum):
    """Availability state of a configured root."""

    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"


class FilePresence(StrEnum):
    """Presence state of a file in the inventory."""

    PRESENT = "present"
    MISSING = "missing"


class ProbeStatus(StrEnum):
    """Status of a file probe operation."""

    SUCCESS = "success"
    FAILED = "failed"
    TIMEOUT = "timeout"
    NO_VIDEO_STREAM = "no_video_stream"
    PENDING = "pending"


@dataclass(frozen=True)
class VideoStreamInfo:
    """Information about a video stream."""

    index: int
    codec_name: str
    codec_long_name: str | None = None
    width: int | None = None
    height: int | None = None
    coded_width: int | None = None
    coded_height: int | None = None
    sample_aspect_ratio: str | None = None
    display_aspect_ratio: str | None = None
    avg_frame_rate: str | None = None
    r_frame_rate: str | None = None
    pixel_format: str | None = None
    bits_per_raw_sample: int | None = None
    field_order: str | None = None
    rotation: int | None = None
    bitrate: int | None = None
    duration: float | None = None
    frame_count: int | None = None


@dataclass(frozen=True)
class AudioStreamInfo:
    """Information about an audio stream."""

    index: int
    codec_name: str
    codec_long_name: str | None = None
    sample_rate: int | None = None
    channel_count: int | None = None
    channel_layout: str | None = None
    bitrate: int | None = None
    duration: float | None = None


@dataclass(frozen=True)
class ContainerMetadata:
    """Container-level metadata from FFprobe."""

    format_name: str
    format_long_name: str | None = None
    duration: float | None = None
    size: int | None = None
    bitrate: int | None = None
    start_time: float | None = None
    tags: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class FileMetadata:
    """Complete metadata for a video file."""

    container: ContainerMetadata
    video_streams: list[VideoStreamInfo]
    audio_streams: list[AudioStreamInfo]
    subtitle_stream_count: int = 0

    @property
    def has_video(self) -> bool:
        """Check if the file has at least one video stream."""
        return len(self.video_streams) > 0

    @property
    def video_stream_count(self) -> int:
        """Get the number of video streams."""
        return len(self.video_streams)

    @property
    def audio_stream_count(self) -> int:
        """Get the number of audio streams."""
        return len(self.audio_streams)


@dataclass(frozen=True)
class ProbeResult:
    """Result of probing a file with FFprobe."""

    status: ProbeStatus
    metadata: FileMetadata | None = None
    error_category: str | None = None
    error_message: str | None = None
    stderr: str = ""
    exit_code: int | None = None
    algorithm_version: str = "1.0"


@dataclass(frozen=True)
class DiscoveredFile:
    """A file discovered during scanning."""

    root_id: int
    original_path: str
    normalized_path_key: str
    file_name: str
    extension: str
    size: int
    mtime_ns: int
    presence: FilePresence = FilePresence.PRESENT
    is_symlink: bool = False
    link_target: str | None = None


@dataclass(frozen=True)
class ProgressEvent:
    """Structured progress event for scan operations."""

    phase: str
    completed_count: int
    total_count: int | None = None
    current_root: str | None = None
    current_path: str | None = None
    # The other file of a pair, for phases that work on pairs: "comparing A"
    # leaves the reader asking with what, so the pair travels with the event
    peer_path: str | None = None
    cache_hit_count: int = 0
    probe_success_count: int = 0
    error_count: int = 0
    elapsed_seconds: float = 0.0
    message: str = ""


class ScanInterruptedError(Exception):
    """Raised when a pause or stop aborts work that was in flight."""


class _InterruptionWatch:
    """Handle for one in-flight operation that a pause or stop can abort."""

    __slots__ = ("_interrupt", "interrupted")

    def __init__(self, interrupt: Callable[[], None]) -> None:
        self._interrupt = interrupt
        self.interrupted = False

    def fire(self) -> None:
        self.interrupted = True
        self._interrupt()


class CancellationToken:
    """Token for signalling cancellation and pause of long-running work.

    Work that owns a child process registers an interrupt callback with
    :meth:`watch_interrupt`. Pause and cancel fire those callbacks at once,
    so a unit in flight dies where it stands instead of finishing; the
    interrupted unit is retried after a resume and abandoned on a cancel.
    Work without a child process still checks in at file and pair
    boundaries with :meth:`wait_if_paused`. A unit that is killed never
    writes a row, so nothing half-finished survives.
    """

    def __init__(self) -> None:
        self._cancelled = False
        self._paused = False
        self._condition = threading.Condition()
        self._watches: set[_InterruptionWatch] = set()

    def cancel(self) -> None:
        """Signal cancellation, wake a paused worker, abort the unit at once."""
        with self._condition:
            self._cancelled = True
            self._condition.notify_all()
        self._fire_watches()

    def is_cancelled(self) -> bool:
        """Check if cancellation has been requested."""
        return self._cancelled

    def pause(self) -> None:
        """Pause now: abort the unit in flight and hold new work."""
        with self._condition:
            self._paused = True
        self._fire_watches()

    def resume(self) -> None:
        """Resume a paused scan."""
        with self._condition:
            self._paused = False
            self._condition.notify_all()

    def is_paused(self) -> bool:
        """Whether a pause has been requested and not resumed."""
        with self._condition:
            return self._paused and not self._cancelled

    def is_interrupted(self) -> bool:
        """Whether in-flight work should be abandoned."""
        with self._condition:
            return self._paused or self._cancelled

    def wait_if_paused(self) -> None:
        """Block while paused, returning immediately when cancelled."""
        with self._condition:
            while self._paused and not self._cancelled:
                self._condition.wait()

    @contextlib.contextmanager
    def watch_interrupt(self, interrupt: Callable[[], None]) -> Iterator[_InterruptionWatch]:
        """Fire *interrupt* if a pause or cancel lands while the watch lives."""
        watch = _InterruptionWatch(interrupt)
        with self._condition:
            self._watches.add(watch)
            interrupted = self._paused or self._cancelled
        try:
            if interrupted:
                watch.fire()
            yield watch
        finally:
            with self._condition:
                self._watches.discard(watch)

    def _fire_watches(self) -> None:
        with self._condition:
            watches = list(self._watches)
        for watch in watches:
            watch.fire()

    def reset(self) -> None:
        """Reset the cancellation and pause state."""
        with self._condition:
            self._cancelled = False
            self._paused = False
            self._condition.notify_all()
