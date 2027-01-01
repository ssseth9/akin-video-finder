"""Display text, sizes, metrics, and colour helpers for the review GUI."""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PySide6.QtGui import QColor

from akin_video_finder.application.analysis import _VIDEO_CODEC_RANK, _parse_fps
from akin_video_finder.configuration.models import MatchingConfig
from akin_video_finder.gui import theme as ui_theme
from akin_video_finder.gui.theme import token
from akin_video_finder.persistence.repository import (
    DISMISS_REASON_FALSE_POSITIVE,
    DISMISS_REASON_KEEP_DUPLICATES,
)

# Similarity-strictness slider endpoints (0 = relaxed, 100 = strict);
# each MatchingConfig threshold is interpolated linearly between them.
# The midpoint lands on the MatchingConfig defaults.
_STRICTNESS_LOOSE: dict[str, Any] = {
    "frame_match_max_distance": 0.15,
    "very_likely_threshold": 0.85,
    "very_likely_mean_distance": 0.12,
    "possible_threshold": 0.55,
    "possible_min_matched_frames": 4,
    "signature_min_shared_frames": 1,
    "signature_max_hamming": 14,
}
_STRICTNESS_TIGHT: dict[str, Any] = {
    "frame_match_max_distance": 0.06,
    "very_likely_threshold": 0.95,
    "very_likely_mean_distance": 0.05,
    "possible_threshold": 0.85,
    "possible_min_matched_frames": 10,
    "signature_min_shared_frames": 3,
    "signature_max_hamming": 6,
}

# Human wording for each classification. The pair header shows this as plain
# text; the status dot and the match chip take their hue from the match
# fraction instead, so a 100 % pair is green whichever named band it is in.
_CLASS_LABELS: dict[str, str] = {
    "EXACT": "Exact copy",
    "VERY_LIKELY": "Very likely duplicate",
    "POSSIBLE": "Possible duplicate",
}


def _strictness_fields(value: int) -> dict[str, Any]:
    """Interpolate the matching thresholds for a 0-100 strictness value.

    Piecewise, anchored on the MatchingConfig defaults at 50: the two ends
    keep the measured loose/tight values, and returning the slider to the
    middle reproduces the untouched defaults. A straight line between the
    ends did not — its midpoint was 0.105 / 0.085 / 7 frames where the
    defaults are 0.10 / 0.08 / 6, so merely visiting the slider rewrote the
    thresholds the first scan ran with.
    """
    t = value / 100.0
    middle = 0.5
    fields: dict[str, Any] = {}
    defaults = MatchingConfig()
    for key, lo in _STRICTNESS_LOOSE.items():
        hi = _STRICTNESS_TIGHT[key]
        mid = getattr(defaults, key)
        if t <= middle:
            v = lo + (t / middle) * (mid - lo)
        else:
            v = mid + ((t - middle) / (1.0 - middle)) * (hi - mid)
        fields[key] = round(v) if isinstance(lo, int) else round(v, 3)
    return fields


def _ui_color(light: str, dark: str) -> str:
    """Pick a text color readable on the active theme."""
    return ui_theme.ui_color(light, dark)


def _with_alpha(color: str, alpha: float) -> str:
    """The same RGB with a QSS alpha, for a wash or an outline."""
    c = QColor(color)
    return f"rgba({c.red()},{c.green()},{c.blue()},{alpha:.2f})"


def _match_color(fraction: float, floor: float) -> str:
    """Hue for a match percentage: amber at the review floor, green at 100 %.

    The percentage text rendered in one grey, so an 83 % pair and a 100 %
    pair looked alike in a list sorted by exactly that number. Hue carries the
    value instead — the active theme's warning amber at the lowest score a
    review shows, its success green at a certain one — so the eye sorts the
    page before it reads a single figure. The pair's class badge stays on the
    semantic palette; only this number is a continuous scale.

    The ramp deliberately stops at amber rather than continuing into red.
    A low confidence is weak evidence, not an error: red is the state palette's
    danger colour, and a page of possible duplicates must not look like a page
    of failures.  The hue is taken from the theme's own warning and success
    endpoints so "amber" and "green" keep meaning the same thing here as they
    do everywhere else.

    The ramp is a data scale, not a state colour, so it is exempt from the
    semantic palette's red=danger rule.  Its lightness is clamped against the
    page surface because the review measured the old floor hue at 3.60:1 dark
    and 3.07–3.41:1 light; contrast is a readability property, not a design
    taste.
    """
    span = max(1e-6, 1.0 - floor)
    t = min(1.0, max(0.0, (fraction - floor) / span))
    amber_hue = QColor(token("warning")).hslHueF()
    green_hue = QColor(token("success")).hslHueF()
    hue = (amber_hue + (green_hue - amber_hue) * t) % 1.0
    raw = QColor.fromHslF(hue, 0.70, 0.60 if ui_theme.dark_theme() else 0.35)
    page = QColor(token("page"))
    return ui_theme.ensure_contrast(raw, page, 4.5).name()


def _count(n: int, singular: str, plural: str | None = None) -> str:
    """Format a count with its unit: "1 pair", "2 pairs"."""
    if n == 1:
        return f"{n:,} {singular}"
    return f"{n:,} {plural or singular + 's'}"


def _savings_text(minimum: int, maximum: int) -> str:
    """The recoverable figure, a range unless certainty and estimate agree.

    The high end treats every shown pair as a duplicate; the low end counts
    only the 100 % ones. A single number read as a promise even when the page
    held pairs scored in the fifties, and a reviewer deciding whether the
    cleanup is worth starting deserves to see how much of it rests on the weak
    candidates.

    A zero low end is the one case where the range is not useful: "~0.0–14.7"
    reads like a broken estimate.  It renders as "Up to 14.7" because there is
    no certain floor to hide; a non-zero range keeps both numbers and spells
    the interval out ("From 1.0 to 2.0").
    """
    if maximum <= 0:
        return ""
    low = _size_text(minimum)
    high = _size_text(maximum)
    if minimum <= 0:
        return f"Up to {high} recoverable"
    if low == high:
        return f"~{high} recoverable"
    # Both ends usually share a unit; state it once — "From 1.0 to 2.0 GB"
    low_number, _, low_unit = low.rpartition(" ")
    if low_unit and low.endswith(low_unit) and high.endswith(f" {low_unit}"):
        return f"From {low_number} to {high} recoverable"
    return f"From {low} to {high} recoverable"


def _join_and(parts: list[str]) -> str:
    """Join phrases the way prose does: "a", "a and b", "a, b and c"."""
    if len(parts) <= 1:
        return parts[0] if parts else ""
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _duration(seconds: float) -> str:
    """Human duration: "840 ms", "26.9 s", "3 m 12 s"."""
    if seconds < 1:
        return f"{seconds * 1000:.0f} ms"
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, secs = divmod(round(seconds), 60)
    return f"{minutes} m {secs} s"


def _pair_key(first: str, second: str) -> tuple[str, str]:
    """Order-independent key for a pair of identities (paths or contents)."""
    return (first, second) if first <= second else (second, first)


# A drive letter or UNC share — the shapes error strings put paths in
_PATH_IN_TEXT = re.compile(r'(?:[A-Za-z]:|\\\\|(?<=\s)/)[^<>|"\r\n]*')
_SPACE_RUN = re.compile(r" {2,}")


def _path_in(text: str) -> str | None:
    """The first existing path named inside ``text``, if any.

    Error strings append detail after the path ("… video.mp4 (0/12 usable
    frames)"), so the match is trimmed back a word at a time until what is
    left names something on disk.
    """
    for match in _PATH_IN_TEXT.finditer(text):
        candidate = match.group(0).rstrip(" ,;:)")
        while candidate and not Path(candidate).exists():
            cut = candidate.rfind(" ")
            if cut <= 2:  # "P:" alone — nothing left to trim to
                break
            candidate = candidate[:cut].rstrip(" ,;:)")
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _relative_age(stamp: str | None) -> str:
    """Human age of an ISO-8601 timestamp, e.g. "12 min ago"."""
    if not stamp:
        return "unknown"
    try:
        when = datetime.fromisoformat(stamp)
    except ValueError:
        return stamp
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    seconds = (datetime.now(UTC) - when).total_seconds()
    if seconds < 90:
        return "just now"
    minutes = seconds / 60
    if minutes < 90:
        return f"{round(minutes)} min ago"
    hours = minutes / 60
    if hours < 36:
        return f"{round(hours)} h ago"
    return f"{round(hours / 24)} days ago"


def _file_metrics(file_row: dict[str, Any], probe: dict[str, Any] | None) -> dict[str, float]:
    """Sortable metric values for a file."""
    duration = float(probe["container_duration"] or 0.0) if probe else 0.0
    width = int(probe["primary_video_width"] or 0) if probe else 0
    height = int(probe["primary_video_height"] or 0) if probe else 0
    bitrate = float(probe["container_bitrate"] or 0.0) if probe else 0.0
    codec = str(probe["primary_video_codec"] or "").lower() if probe else ""
    fps = _parse_fps(probe["primary_video_fps"] if probe else None)
    return {
        "size": float(file_row["size"]),
        "duration": duration,
        "resolution": float(width * height),
        "fps": fps,
        "bitrate": bitrate,
        "codec": float(_VIDEO_CODEC_RANK.get(codec, 0)),
    }


def _format_size(size: int | float) -> str:
    """A file size in the unit a person reads: GB, MB or KB."""
    value = float(size)
    if value <= 0:
        return "?"
    if value >= 1e9:
        return f"{value / 1e9:,.2f} GB"
    if value >= 1e6:
        return f"{value / 1e6:,.0f} MB"
    return f"{value / 1e3:,.0f} KB"


def _size_text(value: int | float) -> str:
    """A sum of file sizes with one decimal, in its own unit.

    The chips print a single file's size at a glance, but a savings total or a
    delete confirmation is a figure someone acts on: a 4.1 MB pair rendered as
    "0.0 GB" by the old GB-only format. One decimal keeps 4.1 MB and 1.5 GB
    readable, and the unit follows the magnitude instead of the context.
    """
    size = float(value)
    if size >= 1e9:
        return f"{size / 1e9:,.1f} GB"
    if size >= 1e6:
        return f"{size / 1e6:,.1f} MB"
    if size >= 1e3:
        return f"{size / 1e3:,.0f} KB"
    return f"{size:,.0f} B"


def _format_duration(seconds: float) -> str:
    """Fixed HH:MM:SS.mmm — the precision the keeper ranking compares.

    Human ``m:ss`` reads better but hides the sub-second differences that make
    one copy the keeper; the review's answer is one uniform, exact format, not
    a mixed human/precise pair.
    """
    if seconds <= 0:
        return "?"
    total_ms = int(round(seconds * 1000))
    hours, rest = divmod(total_ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    whole_seconds, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d}.{millis:03d}"


_VIDEO_CODEC_LABELS: dict[str, str] = {
    "h264": "H.264",
    "avc": "H.264",
    "h265": "HEVC",
    "hevc": "HEVC",
    "mpeg4": "MPEG-4",
    "mpeg2video": "MPEG-2",
    "vp8": "VP8",
    "vp9": "VP9",
    "av1": "AV1",
    "vc1": "VC-1",
    "wmv3": "WMV3",
    "theora": "Theora",
}


def _format_codec(codec: str) -> str:
    """A codec's display name; unknown codecs keep their raw spelling."""
    raw = codec.strip()
    if not raw:
        return "?"
    return _VIDEO_CODEC_LABELS.get(raw.lower(), raw.upper())


def _format_bitrate(bitrate: float) -> str:
    """Bitrate in Mbps, or kbps below one Mbps."""
    if bitrate <= 0:
        return "?"
    if bitrate >= 1e6:
        return f"{bitrate / 1e6:,.2f} Mbps"
    return f"{bitrate / 1e3:,.0f} kbps"


def _format_fps(value: Any) -> str:
    """Frames per second, from FFprobe's rational or plain form."""
    fps = _parse_fps(value)
    if fps <= 0:
        return "?"
    # Two decimals keep 29.97 and 23.98 while 25 and 50 stay whole numbers
    return f"{fps:.2f}".rstrip("0").rstrip(".") + " fps"


def _metric_text(file_row: dict[str, Any], probe: dict[str, Any] | None) -> dict[str, str]:
    """Display text for each metric, in the review's reading order."""
    duration = float(probe["container_duration"] or 0.0) if probe else 0.0
    width = int(probe["primary_video_width"] or 0) if probe else 0
    height = int(probe["primary_video_height"] or 0) if probe else 0
    bitrate = float(probe["container_bitrate"] or 0.0) if probe else 0.0
    codec = str(probe["primary_video_codec"] or "") if probe else ""
    fps = probe["primary_video_fps"] if probe else None
    return {
        "resolution": f"{width:,} × {height:,}" if width and height else "?",
        "fps": _format_fps(fps),
        "bitrate": _format_bitrate(bitrate),
        "codec": _format_codec(codec),
        "duration": _format_duration(duration),
        "size": _format_size(file_row["size"]),
    }


_DISMISS_REASON_TEXTS: dict[str, str] = {
    DISMISS_REASON_KEEP_DUPLICATES: "Kept duplicates",
    DISMISS_REASON_FALSE_POSITIVE: "False positive",
}


def _dismiss_reason_text(reason: str | None) -> str:
    """The human label for a stored dismissal reason."""
    return _DISMISS_REASON_TEXTS.get(reason or "", "Not recorded")
