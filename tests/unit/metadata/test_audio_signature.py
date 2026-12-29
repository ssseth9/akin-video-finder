"""Audio signature extraction and caching.

A window that never decodes used to be reported as an empty signature,
which the cache stored as "this file has no audio". Scan-time disk
contention made that happen to files that do have a track, and the
divergence gate then skipped them for good. These tests pin the
distinction: only ffprobe decides whether a file has audio, and a failed
decode is never cached.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from akin_video_finder.metadata import audio as audio_mod


@pytest.fixture()
def no_decode(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every window decode fails."""
    attempted: list[Path] = []

    def fake_decode(
        file_path: Path,
        start_seconds: float,
        window_seconds: float,
        sample_rate: int,
        ffmpeg_path: str,
        timeout_seconds: int,
        cancellation_token: object = None,
    ) -> None:
        attempted.append(file_path)
        return None

    monkeypatch.setattr(audio_mod, "_decode_pcm", fake_decode)
    return attempted


@pytest.fixture()
def fixed_pcm(monkeypatch: pytest.MonkeyPatch):
    """Every window decodes to the same small tone."""

    def fake_decode(
        file_path: Path,
        start_seconds: float,
        window_seconds: float,
        sample_rate: int,
        ffmpeg_path: str,
        timeout_seconds: int,
        cancellation_token: object = None,
    ) -> np.ndarray:
        t = np.arange(2048, dtype=np.float32) / sample_rate
        return np.sin(2.0 * np.pi * 440.0 * t)

    monkeypatch.setattr(audio_mod, "_decode_pcm", fake_decode)


class TestFailedDecode:
    def test_all_windows_failing_is_an_error_not_a_signature(self, no_decode: list[Path]) -> None:
        sig, windows, error = audio_mod.extract_audio_signature(
            Path("e:/vids/busy.mp4"), 300.0, windows=8
        )
        assert sig is None
        assert windows == 0
        assert error is not None
        assert "no window decoded" in error
        assert "busy.mp4" in error

    def test_the_extractor_stops_after_three_consecutive_failures(
        self, no_decode: list[Path]
    ) -> None:
        # A dead file must not cost one timeout per window.
        audio_mod.extract_audio_signature(Path("e:/vids/dead.mp4"), 3600.0, windows=8)
        assert len(no_decode) == 3


class TestSuccessfulDecode:
    def test_signature_is_one_band_vector_per_window(self, fixed_pcm: None) -> None:
        bands = 16
        sig, windows, error = audio_mod.extract_audio_signature(
            Path("e:/vids/ok.mp4"), 300.0, windows=8, bands=bands
        )
        assert error is None
        assert windows == 8
        assert sig is not None
        decoded = audio_mod.decode_audio_signature(sig, bands)
        assert decoded is not None
        starts, vectors, _ = decoded
        assert len(starts) == 8
        assert vectors.shape == (8, bands)

    def test_windows_are_loudness_normalized_bytes(self, fixed_pcm: None) -> None:
        sig, windows, _ = audio_mod.extract_audio_signature(
            Path("e:/vids/ok.mp4"), 300.0, windows=8, bands=8
        )
        assert sig is not None
        decoded = audio_mod.decode_audio_signature(sig, 8)
        assert decoded is not None
        _starts, vectors, _ = decoded
        assert vectors.max() == 255  # the strongest band is pinned to full


class TestDistance:
    def test_empty_signature_never_matches(self) -> None:
        assert audio_mod.audio_distance(b"", b"\x00" * 64, 32) == 1.0
        assert audio_mod.audio_distance(b"\x00" * 64, b"", 32) == 1.0

    def test_identical_signatures_are_zero(self) -> None:
        sig = bytes(range(32))
        assert audio_mod.audio_distance(sig, sig, 32) == 0.0

    def test_shifted_signatures_compare_at_the_offset(self) -> None:
        bands = 4
        a = np.tile(np.array([10, 20, 30, 40], dtype=np.uint8), (8, 1))
        b = a.copy()

        assert (
            audio_mod.audio_distance_shifted(
                a.tobytes(), b.tobytes(), bands, 30.0, 30.0, 0.0, 2.0, 8
            )
            == 0.0
        )

    def test_shifted_signatures_detect_divergence(self) -> None:
        bands = 4
        a = np.tile(np.array([10, 20, 30, 40], dtype=np.uint8), (8, 1))
        b = np.tile(np.array([200, 210, 220, 230], dtype=np.uint8), (8, 1))

        distance = audio_mod.audio_distance_shifted(
            a.tobytes(), b.tobytes(), bands, 30.0, 30.0, 0.0, 2.0, 8
        )

        assert distance > 0.5


class TestMissingWindowAlignment:
    def test_a_missing_middle_window_does_not_shift_later_windows(self) -> None:
        bands = 4
        starts = [10.0, 20.0, 30.0]
        full = [
            np.array([0, 0, 0, 0], dtype=np.uint8),
            np.array([100, 100, 100, 100], dtype=np.uint8),
            np.array([200, 200, 200, 200], dtype=np.uint8),
        ]
        a = audio_mod.encode_audio_signature([10.0, 30.0], [full[0], full[2]], bands, 2.0)
        b = audio_mod.encode_audio_signature(starts, full, bands, 2.0)

        assert audio_mod.audio_distance(a, b, bands, 100.0, 100.0) == 0.0

    def test_speed_mode_uses_the_duration_scale(self) -> None:
        bands = 4
        starts = [5.0, 10.0, 15.0, 20.0]
        values = [
            np.array([value, value, value, value], dtype=np.uint8) for value in (10, 60, 120, 200)
        ]
        a = audio_mod.encode_audio_signature(starts, values, bands, 2.0)
        scaled_starts = [start * 2.0 for start in starts]
        b = audio_mod.encode_audio_signature(scaled_starts, values, bands, 2.0)

        assert (
            audio_mod.audio_distance_shifted(a, b, bands, 30.0, 60.0, 0.0, 2.0, 4, time_scale=2.0)
            == 0.0
        )
        assert audio_mod.audio_distance_shifted(a, b, bands, 30.0, 60.0, 0.0, 2.0, 4) > 0.1


class TestWindowStarts:
    def test_windows_stay_inside_the_file(self) -> None:
        starts = audio_mod.audio_window_starts(600.0, 8, 2.0)
        assert len(starts) == 8
        assert starts[0] >= 0.0
        assert starts[-1] + 2.0 <= 600.0

    def test_short_file_collapses_to_one_window(self) -> None:
        starts = audio_mod.audio_window_starts(1.0, 8, 2.0)
        assert starts == [0.0]
