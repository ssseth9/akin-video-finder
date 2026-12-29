"""Audio fingerprinting for perceptual matching.

Extracts a coarse spectral signature: short PCM windows sampled
uniformly across the duration, each reduced to log-band energies,
loudness-normalized and quantized to bytes. Same-content duplicates
share their audio track even when the video was re-encoded or upscaled;
same-scene-different-content (generated variants, studio episodes)
usually diverges.

Dependency-free: FFmpeg decodes to raw PCM, NumPy does the FFT.
"""

import logging
import struct
import subprocess
import time
from pathlib import Path

import numpy as np

from akin_video_finder.core.models import CancellationToken
from akin_video_finder.metadata.frames import run_ffmpeg_bounded

logger = logging.getLogger(__name__)

# Bump when the extraction/quantization changes
AUDIO_ALGORITHM_VERSION = "spec32-v2"

_AUDIO_SIGNATURE_MAGIC = b"AVAS"
_AUDIO_SIGNATURE_FORMAT_VERSION = 1
_AUDIO_HEADER = struct.Struct("<4sBHHf")


def encode_audio_signature(
    starts: list[float],
    vectors: list[np.ndarray],
    bands: int,
    window_seconds: float,
) -> bytes:
    """Pack window start times and band vectors into a versioned blob."""
    header = _AUDIO_HEADER.pack(
        _AUDIO_SIGNATURE_MAGIC,
        _AUDIO_SIGNATURE_FORMAT_VERSION,
        len(vectors),
        bands,
        window_seconds,
    )
    start_bytes = np.asarray(starts, dtype=np.float32).tobytes()
    vector_bytes = b"".join(np.asarray(v, dtype=np.uint8).tobytes() for v in vectors)
    return header + start_bytes + vector_bytes


def decode_audio_signature(
    signature: bytes, bands: int
) -> tuple[np.ndarray, np.ndarray, float] | None:
    """Parse a signature blob into (starts, vectors, window_seconds).

    Legacy blobs (bare uint8 window vectors without a header) are accepted so
    old tests and stored rows still compare; callers that know the duration
    can rebuild their starts. Returns None for an empty or malformed blob.
    """
    if not signature:
        return None
    if signature[:4] == _AUDIO_SIGNATURE_MAGIC:
        if len(signature) < _AUDIO_HEADER.size:
            return None
        _, version, count, blob_bands, window_seconds = _AUDIO_HEADER.unpack_from(signature)
        if version != _AUDIO_SIGNATURE_FORMAT_VERSION or blob_bands != bands or count == 0:
            return None
        start_end = _AUDIO_HEADER.size + count * 4
        vector_end = start_end + count * bands
        if len(signature) < vector_end:
            return None
        starts = np.frombuffer(signature, dtype="<f4", count=count, offset=_AUDIO_HEADER.size)
        vectors = np.frombuffer(
            signature, dtype=np.uint8, count=count * bands, offset=start_end
        ).reshape(count, bands)
        return np.asarray(starts, dtype=np.float64), vectors, float(window_seconds)
    if len(signature) % bands:
        return None
    count = len(signature) // bands
    if count == 0:
        return None
    vectors = np.frombuffer(signature, dtype=np.uint8).reshape(count, bands)
    return np.asarray([], dtype=np.float64), vectors, 0.0


def audio_window_starts(
    duration_seconds: float, windows: int, window_seconds: float
) -> list[float]:
    """Uniform window start positions across 5%-95% of the duration."""
    span = max(0.0, duration_seconds - window_seconds)
    start = duration_seconds * 0.05
    end = duration_seconds * 0.95 - window_seconds
    if windows <= 1 or end <= start:
        return [min(start, span)]
    step = (end - start) / (windows - 1)
    return [start + i * step for i in range(windows)]


def _decode_pcm(
    file_path: Path,
    start_seconds: float,
    window_seconds: float,
    sample_rate: int,
    ffmpeg_path: str,
    timeout_seconds: int,
    cancellation_token: CancellationToken | None = None,
) -> np.ndarray | None:
    """Decode a mono PCM window as float32 samples, or None on failure."""
    args = [
        ffmpeg_path,
        "-v",
        "error",
        "-ss",
        f"{start_seconds:.3f}",
        "-i",
        str(file_path),
        "-t",
        f"{window_seconds:.3f}",
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        "f32le",
        "-",
    ]
    # Retry timeouts once — during a scan, dozens of concurrent ffmpeg
    # jobs contend for the same disks and a 0.2s decode can blow the
    # timeout on a perfectly healthy file. A genuinely dead file still
    # fails fast via the consecutive-failure cutoff upstream.
    result = None
    for _ in range(2):
        try:
            result = run_ffmpeg_bounded(
                args, timeout_seconds, cancellation_token=cancellation_token
            )
            break
        except subprocess.TimeoutExpired:
            time.sleep(0.5)
        except OSError as e:
            logger.warning(f"audio decode failed for {file_path}: {e}")
            return None
    if result is None:
        logger.warning(f"audio decode failed for {file_path}: decode timed out")
        return None
    pcm = np.frombuffer(result.stdout, dtype=np.float32)
    return pcm if pcm.size else None


def _band_energies(pcm: np.ndarray, sample_rate: int, bands: int) -> np.ndarray:
    """Log-spaced band energies, loudness-normalized to [0,1] uint8-scale.

    Silence (peak below ~-60 dBFS) returns a zero vector so silent
    windows compare equal instead of amplifying decode noise.
    """
    spectrum = np.abs(np.fft.rfft(pcm * np.hanning(pcm.size)))
    freqs = np.fft.rfftfreq(pcm.size, 1.0 / sample_rate)
    # Log-spaced edges between 50 Hz and Nyquist
    edges = np.geomspace(50.0, sample_rate / 2, bands + 1)
    out = np.zeros(bands, dtype=np.float64)
    for i in range(bands):
        sel = (freqs >= edges[i]) & (freqs < edges[i + 1])
        if sel.any():
            out[i] = spectrum[sel].mean()
    db = 20.0 * np.log10(out + 1e-12)
    peak = db.max()
    if peak < -60.0:
        return np.zeros(bands, dtype=np.uint8)
    norm = np.clip((db - peak) / 60.0 + 1.0, 0.0, 1.0)
    return (norm * 255.0).astype(np.uint8)


def extract_audio_signature(
    file_path: Path,
    duration_seconds: float,
    ffmpeg_path: str = "ffmpeg",
    timeout_seconds: int = 30,
    windows: int = 8,
    window_seconds: float = 2.0,
    sample_rate: int = 11025,
    bands: int = 32,
    cancellation_token: CancellationToken | None = None,
) -> tuple[bytes | None, int, str | None]:
    """Extract the audio signature for a file.

    Returns (signature_bytes, usable_windows, error). signature is
    usable_windows*bands uint8; None with an error string when no window
    decoded. An all-failed decode is reported as an error rather than an
    empty signature on purpose: it is indistinguishable from a transient
    timeout, and callers already skip files that ffprobe says carry no
    audio stream, so an empty result must never be cached as "silent".
    """
    # ffmpeg_pathological marks files whose multi-input batches blew the
    # RSS cap — audio windows are single-input spawns that stay small,
    # so marked files still get decoded rather than skipped
    starts = audio_window_starts(duration_seconds, windows, window_seconds)
    vectors: list[np.ndarray] = []
    used_starts: list[float] = []
    consecutive_failures = 0
    for t in starts:
        pcm = _decode_pcm(
            file_path,
            t,
            window_seconds,
            sample_rate,
            ffmpeg_path,
            timeout_seconds,
            cancellation_token=cancellation_token,
        )
        if pcm is None:
            # Same fail-fast as frame extraction: a broken file makes
            # every window cost a full timeout — bail after a few
            consecutive_failures += 1
            if consecutive_failures >= 3:
                break
            continue
        consecutive_failures = 0
        vectors.append(_band_energies(pcm, sample_rate, bands))
        used_starts.append(t)
    if not vectors:
        return None, 0, f"Audio signature failed for {file_path}: no window decoded"
    return (
        encode_audio_signature(used_starts, vectors, bands, window_seconds),
        len(vectors),
        None,
    )


def audio_distance(
    sig_a: bytes,
    sig_b: bytes,
    bands: int,
    duration_a: float | None = None,
    duration_b: float | None = None,
) -> float:
    """Mean band distance between two signatures by normalized position.

    When start times are stored (the current format), each window maps to
    its nearest neighbour by fraction of the file duration, so a missing
    window in the middle of one file does not shift all later comparisons.
    Legacy bare-vector signatures fall back to index alignment.
    Returns [0,1]; 1.0 when either signature is empty.
    """
    decoded_a = decode_audio_signature(sig_a, bands)
    decoded_b = decode_audio_signature(sig_b, bands)
    if decoded_a is None or decoded_b is None:
        return 1.0
    starts_a, a, _ = decoded_a
    starts_b, b, _ = decoded_b
    if len(starts_a) and len(starts_b) and duration_a and duration_b:
        best_diffs: list[float] = []
        if len(a) <= len(b):
            short_start, short_vec = starts_a, a
            long_start, long_vec = starts_b, b
            short_dur, long_dur = duration_a, duration_b
        else:
            short_start, short_vec = starts_b, b
            long_start, long_vec = starts_a, a
            short_dur, long_dur = duration_b, duration_a
        if short_dur > 0 and long_dur > 0:
            for i, start in enumerate(short_start):
                target = float(start) / short_dur
                j = int(np.argmin(np.abs(long_start / long_dur - target)))
                best_diffs.append(
                    float(
                        np.abs(short_vec[i].astype(np.int16) - long_vec[j].astype(np.int16)).mean()
                        / 255.0
                    )
                )
            return float(np.mean(best_diffs)) if best_diffs else 1.0
    n_a, n_b = len(a), len(b)
    if n_a == 0 or n_b == 0:
        return 1.0
    s, longer = (a, b) if n_a <= n_b else (b, a)
    js = np.rint(np.arange(len(s)) * (len(longer) - 1) / max(1, len(s) - 1)).astype(int)
    return float(np.abs(s.astype(np.int16) - longer[js].astype(np.int16)).mean() / 255.0)


def audio_distance_shifted(
    sig_a: bytes,
    sig_b: bytes,
    bands: int,
    duration_a: float,
    duration_b: float,
    offset_seconds: float,
    window_seconds: float,
    windows: int,
    time_scale: float = 1.0,
) -> float:
    """Mean band distance for a known timeline offset.

    Window i of A is matched to the B window whose start time is nearest
    to A's start * time_scale + offset. ``time_scale`` is 1.0 for a trim
    and the duration ratio for a re-timed (speed) copy. Windows with no
    overlap are skipped. Returns [0,1]; 1.0 when either signature is empty
    or no window overlaps.
    """
    decoded_a = decode_audio_signature(sig_a, bands)
    decoded_b = decode_audio_signature(sig_b, bands)
    if decoded_a is None or decoded_b is None:
        return 1.0
    starts_a, a, _ = decoded_a
    starts_b, b, _ = decoded_b
    if len(starts_a) == 0:
        starts_a = np.asarray(audio_window_starts(duration_a, windows, window_seconds)[: len(a)])
    if len(starts_b) == 0:
        starts_b = np.asarray(audio_window_starts(duration_b, windows, window_seconds)[: len(b)])
    if len(starts_b) == 0 or len(starts_a) == 0:
        return 1.0
    diffs: list[float] = []
    for i, start in enumerate(starts_a):
        target = float(start) * time_scale + offset_seconds
        j = int(np.argmin(np.abs(starts_b - target)))
        if abs(float(starts_b[j]) - target) > window_seconds:
            continue
        diffs.append(float(np.abs(a[i].astype(np.int16) - b[j].astype(np.int16)).mean() / 255.0))
    if not diffs:
        return 1.0
    return float(np.mean(diffs))
