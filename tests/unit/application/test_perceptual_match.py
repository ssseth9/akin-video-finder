"""Unit tests for candidate blocking and the duration gate."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

import akin_video_finder.application.perceptual_match as pm
from akin_video_finder.application.perceptual_match import (
    FingerprintData,
    PerceptualMatchResult,
    PerceptualMatchService,
    SignatureData,
)
from akin_video_finder.configuration.models import MatchingConfig
from akin_video_finder.persistence.repository import DatabaseRepository

SIZE = 16
FRAME_BYTES = SIZE * SIZE
FRAMES = 12


def test_cache_versions_track_height_and_audio_window() -> None:
    """A changed frame height or audio window must invalidate the cache."""
    base = MatchingConfig()
    taller = replace(base, frame_height=base.frame_height + 1)
    longer_audio = replace(base, audio_window_seconds=base.audio_window_seconds + 0.5)
    no_crop = replace(base, crop_detect=False)
    repo = MagicMock()
    a = PerceptualMatchService(repo, base)
    b = PerceptualMatchService(repo, taller)
    c = PerceptualMatchService(repo, longer_audio)
    d = PerceptualMatchService(repo, no_crop)

    assert a._fp_version != b._fp_version
    assert a._sig_version != b._sig_version
    assert a._bag_version != b._bag_version
    assert a._audio_version != c._audio_version
    # Crop is applied to signature/fingerprint frames only. Head bags
    # decode uncropped windows, so their cache must survive the toggle.
    assert a._fp_version != d._fp_version
    assert a._sig_version != d._sig_version
    assert a._bag_version == d._bag_version


def _gradient(shift: int = 0) -> bytes:
    """16x16 frame with a left-to-right gradient, optionally shifted."""
    return bytes(min(255, (x + shift) * 16) for _y in range(SIZE) for x in range(SIZE))


def _noise(seed: int) -> bytes:
    """Deterministic pseudo-random frame."""
    out = bytearray(FRAME_BYTES)
    value = seed
    for i in range(FRAME_BYTES):
        value = (value * 1103515245 + 12345) & 0x7FFFFFFF
        out[i] = value >> 16 & 0xFF
    return bytes(out)


def _signature(frames: list[bytes], hashes: tuple[int, ...]) -> SignatureData:
    return SignatureData(
        frame_count=len(frames),
        timestamps=tuple(float(i) for i in range(len(frames))),
        frames=b"".join(frames),
        hashes=hashes,
        frame_size=FRAME_BYTES,
    )


@pytest.fixture()
def repo(tmp_path: Path) -> Any:
    r = DatabaseRepository(tmp_path / "test.db")
    yield r
    r.close()


class TestDurationGate:
    """A pair whose shorter copy is under ``min_duration_ratio`` is not compared.

    The gate is a work filter, not a display filter: it runs on what the
    indexes proposed, before a fingerprint, a frame distance or a shift probe
    is spent on the pair. That is the whole point — on the reference library
    half the comparisons were pairs the review list would hide anyway.
    """

    def _service(self, repo: DatabaseRepository, **overrides: Any) -> PerceptualMatchService:
        return PerceptualMatchService(repo, MatchingConfig(**overrides))

    def _files(self, dur_a: float, dur_b: float) -> list[dict[str, Any]]:
        return [
            {
                "id": fid,
                "original_path": f"e:/vids/{fid}.mp4",
                "normalized_path_key": f"e:/vids/{fid}.mp4",
                "_duration": duration,
            }
            for fid, duration in ((1, dur_a), (2, dur_b))
        ]

    @staticmethod
    def _identical() -> dict[int, SignatureData]:
        """Two files whose sparse hashes agree on every frame."""
        full = (1 << 64) - 1
        return {fid: _signature([_gradient()] * FRAMES, (full,) * FRAMES) for fid in (1, 2)}

    def test_pair_below_the_gate_is_never_compared(self, repo: DatabaseRepository) -> None:
        service = self._service(repo)
        service._key_by_id = {1: "e:/vids/1.mp4", 2: "e:/vids/2.mp4"}
        result = PerceptualMatchResult()
        pairs = service._generate_candidate_pairs(
            self._files(600.0, 1200.0), self._identical(), {}, result, None
        )
        assert pairs == []
        assert result.duration_pruned == 1
        # Not merely rejected: the pair never became a candidate, so the dense
        # stages that follow candidate generation never saw it either
        assert result.signature_pairs == 0

    def test_near_equal_lengths_still_compare(self, repo: DatabaseRepository) -> None:
        service = self._service(repo)
        service._key_by_id = {1: "e:/vids/1.mp4", 2: "e:/vids/2.mp4"}
        result = PerceptualMatchResult()
        pairs = service._generate_candidate_pairs(
            self._files(1200.0, 1300.0), self._identical(), {}, result, None
        )
        assert len(pairs) == 1
        assert result.duration_pruned == 0

    def test_a_lower_gate_keeps_the_same_pair(self, repo: DatabaseRepository) -> None:
        # The threshold is a setting, and the boundary is inclusive: a library
        # of scenes inside compilations runs this at ~0.5
        service = self._service(repo, min_duration_ratio=0.5)
        service._key_by_id = {1: "e:/vids/1.mp4", 2: "e:/vids/2.mp4"}
        result = PerceptualMatchResult()
        pairs = service._generate_candidate_pairs(
            self._files(600.0, 1200.0), self._identical(), {}, result, None
        )
        assert len(pairs) == 1
        assert result.duration_pruned == 0

    def test_an_unmeasurable_length_is_never_pruned(self, repo: DatabaseRepository) -> None:
        # The gate skips work that cannot pay off. A missing duration is not
        # evidence of a difference, so it must not hide a pair
        service = self._service(repo)
        service._key_by_id = {1: "e:/vids/1.mp4", 2: "e:/vids/2.mp4"}
        result = PerceptualMatchResult()
        pairs = service._generate_candidate_pairs(
            self._files(0.0, 1200.0), self._identical(), {}, result, None
        )
        assert len(pairs) == 1
        assert result.duration_pruned == 0

    def test_head_bag_candidate_is_pruned_before_the_probe(self, repo: DatabaseRepository) -> None:
        # The head-window index proposes pairs the sparse stages cannot see, so
        # it needs the gate too — a probe is the most expensive thing a scan
        # does with a pair
        service = self._service(repo, head_bag_min_shared=1)
        service._key_by_id = {1: "e:/vids/1.mp4", 2: "e:/vids/2.mp4"}
        full = (1 << 64) - 1
        flipped = full ^ 0x0001_0001_0001_0001
        signatures = {
            1: _signature([_gradient()] * FRAMES, (full,) * FRAMES),
            2: _signature([_noise(3)] * FRAMES, (flipped,) * FRAMES),
        }
        result = PerceptualMatchResult()
        pairs = service._generate_candidate_pairs(
            self._files(600.0, 1200.0),
            signatures,
            {},
            result,
            None,
            {1: (full,), 2: (full,)},
        )
        assert pairs == []
        assert result.duration_pruned == 1
        assert result.offset_probes_candidates == 0


class TestActivePrefilter:
    def _row(self, file_id: int, duration: float) -> dict[str, Any]:
        return {
            "id": file_id,
            "original_path": f"e:/vids/{file_id}.mp4",
            "normalized_path_key": f"e:/vids/{file_id}.mp4",
            "size": 1000 + file_id,
            "mtime_ns": 10 + file_id,
            "_duration": duration,
        }

    def _service(self) -> PerceptualMatchService:
        return PerceptualMatchService(MagicMock(), MatchingConfig())

    def test_isolated_duration_is_skipped(self) -> None:
        service = self._service()
        rows = [self._row(1, 100.0), self._row(2, 200.0), self._row(3, 600.0), self._row(4, 650.0)]
        service._key_by_id = {row["id"]: row["normalized_path_key"] for row in rows}

        active = service._files_with_compatible_peers(rows, {})

        assert [row["id"] for row in active] == [3, 4]

    def test_exact_only_group_needs_no_work(self) -> None:
        service = self._service()
        rows = [self._row(1, 100.0), self._row(2, 100.0)]
        service._key_by_id = {row["id"]: row["normalized_path_key"] for row in rows}

        assert service._files_with_compatible_peers(rows, {1: 1, 2: 1}) == []

    def test_exact_group_with_outside_peer_stays_active(self) -> None:
        service = self._service()
        rows = [self._row(1, 100.0), self._row(2, 100.0), self._row(3, 105.0)]
        service._key_by_id = {row["id"]: row["normalized_path_key"] for row in rows}

        active = service._files_with_compatible_peers(rows, {1: 1, 2: 1})

        assert {row["id"] for row in active} == {1, 2, 3}

    def test_dismissed_only_peer_is_skipped(self) -> None:
        service = self._service()
        rows = [self._row(1, 100.0), self._row(2, 100.0)]
        service._key_by_id = {row["id"]: row["normalized_path_key"] for row in rows}
        service._dismissed = {
            tuple(sorted((rows[0]["normalized_path_key"], rows[1]["normalized_path_key"])))
        }

        assert service._files_with_compatible_peers(rows, {}) == []


class TestHeadBagScope:
    def _row(self, file_id: int, duration: float) -> dict[str, Any]:
        return {
            "id": file_id,
            "original_path": f"e:/vids/{file_id}.mp4",
            "normalized_path_key": f"e:/vids/{file_id}.mp4",
            "size": 1000 + file_id,
            "mtime_ns": 10 + file_id,
            "_duration": duration,
        }

    def test_short_and_far_duration_pairs_need_no_bag(self) -> None:
        service = PerceptualMatchService(MagicMock(), MatchingConfig())
        short = [self._row(1, 10.0), self._row(2, 11.0)]
        far = [self._row(3, 600.0), self._row(4, 1000.0)]
        service._key_by_id = {row["id"]: row["normalized_path_key"] for row in short + far}

        assert service._files_needing_head_bags(short, [], {}) == []
        assert service._files_needing_head_bags(far, [], {}) == []

    def test_signature_pair_covering_the_only_peer_needs_no_bag(self) -> None:
        service = PerceptualMatchService(MagicMock(), MatchingConfig())
        rows = [self._row(1, 600.0), self._row(2, 610.0)]
        service._key_by_id = {row["id"]: row["normalized_path_key"] for row in rows}

        assert service._files_needing_head_bags(rows, [(rows[0], rows[1], False)], {}) == []
        assert [row["id"] for row in service._files_needing_head_bags(rows, [], {})] == [1, 2]


class TestLeadSingleFlight:
    def test_concurrent_probes_share_one_decode(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service = PerceptualMatchService(MagicMock(), MatchingConfig())
        entered = threading.Event()
        calls: list[int] = []

        def fake_window(*args: Any, **kwargs: Any) -> list[bytes]:
            calls.append(1)
            entered.set()
            time.sleep(0.05)
            return [b"x" * 64]

        monkeypatch.setattr(pm, "extract_gray_window", fake_window)
        row = {"id": 7, "original_path": "e:/vids/7.mp4", "_duration": 600.0}
        results: list[list[bytes]] = []
        threads = [
            threading.Thread(target=lambda: results.append(service._lead_frames(row)))
            for _ in range(2)
        ]
        threads[0].start()
        assert entered.wait(1.0)
        threads[1].start()
        for thread in threads:
            thread.join(timeout=2.0)

        assert calls == [1]
        assert results == [[b"x" * 64], [b"x" * 64]]

    def test_failed_decode_is_shared_without_retry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service = PerceptualMatchService(MagicMock(), MatchingConfig())
        entered = threading.Event()
        calls: list[int] = []

        def fake_window(*args: Any, **kwargs: Any) -> list[bytes]:
            calls.append(1)
            entered.set()
            time.sleep(0.05)
            return []

        monkeypatch.setattr(pm, "extract_gray_window", fake_window)
        row = {"id": 7, "original_path": "e:/vids/7.mp4", "_duration": 600.0}
        results: list[list[bytes]] = []
        threads = [
            threading.Thread(target=lambda: results.append(service._lead_frames(row)))
            for _ in range(2)
        ]
        threads[0].start()
        assert entered.wait(1.0)
        threads[1].start()
        for thread in threads:
            thread.join(timeout=2.0)

        assert calls == [1]
        assert results == [[], []]


class TestLazyAudio:
    def _ready(self) -> tuple[PerceptualMatchService, list[list[int]]]:
        repo = MagicMock()
        service = PerceptualMatchService(repo, MatchingConfig())
        calls: list[list[int]] = []

        def ensure(rows: list[dict[str, Any]], result: Any, token: Any) -> dict[int, bytes]:
            calls.append([row["id"] for row in rows])
            return {}

        service._ensure_audio_for_files = ensure  # type: ignore[method-assign]
        return service, calls

    def _fingerprint(self, service: PerceptualMatchService, seeds: list[int]) -> FingerprintData:
        grid = service._sample_grid(60.0)
        frames = [bytes((i * 13 + seed * 37) % 251 for i in range(256)) for seed in seeds]
        return FingerprintData(
            frame_count=len(frames),
            timestamps=tuple(grid[: len(frames)]),
            frames=b"".join(frames),
            frame_size=256,
        )

    def test_possible_pair_does_not_extract_audio(self) -> None:
        service, calls = self._ready()
        row_a = {"id": 1, "original_path": "a", "_duration": 60.0, "size": 1, "mtime_ns": 1}
        row_b = {"id": 2, "original_path": "b", "_duration": 60.0, "size": 1, "mtime_ns": 1}
        fp_a = self._fingerprint(service, [0] * 8 + [1] * 8)
        fp_b = self._fingerprint(service, [0] * 8 + [99] * 8)
        result = PerceptualMatchResult()

        service._compare_pair(1, row_a, row_b, False, {1: fp_a, 2: fp_b}, result)

        assert calls == []
        assert result.possible == 1

    def test_very_likely_pair_extracts_audio_lazily(self) -> None:
        service, calls = self._ready()
        row_a = {"id": 1, "original_path": "a", "_duration": 60.0, "size": 1, "mtime_ns": 1}
        row_b = {"id": 2, "original_path": "b", "_duration": 60.0, "size": 1, "mtime_ns": 1}
        fp = self._fingerprint(service, [0] * 16)
        result = PerceptualMatchResult()

        service._compare_pair(1, row_a, row_b, False, {1: fp, 2: fp}, result)

        assert calls == [[1, 2]]
        assert result.very_likely == 1


class TestSequentialSignature:
    def test_short_file_uses_sequential_extraction(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service = PerceptualMatchService(MagicMock(), MatchingConfig(crop_detect=False))
        seen: list[bool] = []
        frames = [bytes((i * 17 + k) % 251 for i in range(256)) for k in range(12)]

        def fake_extract(*args: Any, **kwargs: Any) -> list[bytes]:
            seen.append(bool(kwargs.get("sequential")))
            return frames

        monkeypatch.setattr(pm, "extract_gray_frames", fake_extract)
        ok, err = service._extract_signature(
            {
                "id": 1,
                "original_path": "e:/vids/1.mp4",
                "size": 1,
                "mtime_ns": 1,
                "_duration": 30.0,
            }
        )
        assert err is None and ok is not None
        assert seen == [True]

        seen.clear()
        ok, err = service._extract_signature(
            {
                "id": 2,
                "original_path": "e:/vids/2.mp4",
                "size": 1,
                "mtime_ns": 1,
                "_duration": 30.1,
            }
        )
        assert err is None and ok is not None
        assert seen == [False]
