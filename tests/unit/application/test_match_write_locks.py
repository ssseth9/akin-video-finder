"""Slow matching work must not hold SQLite's single writer lock.

A scan runs on its own connection while the GUI keeps its connection open.
Any write transaction left open across hashing or frame extraction blocks
every review action with "database is locked" until the scan reaches its next
commit — which can be minutes. These tests pin the commits that release the
lock before the slow phases start.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from akin_video_finder.application.exact_match import ExactMatchService
from akin_video_finder.application.perceptual_match import (
    PerceptualMatchService,
)
from akin_video_finder.configuration.models import MatchingConfig
from akin_video_finder.core.models import RootAvailability
from akin_video_finder.persistence.repository import DatabaseRepository


def _seed_files(tmp_path: Path) -> tuple[DatabaseRepository, int, int]:
    repo = DatabaseRepository(tmp_path / "v.db")
    scan_id = repo.create_scan("0.4.2")
    root_id = repo.get_or_create_root(str(tmp_path), str(tmp_path).casefold())
    repo.create_root_scan_state(scan_id, root_id, RootAvailability.AVAILABLE)
    for name in ("a.mp4", "b.mp4"):
        path = tmp_path / name
        repo.create_file(
            root_id, str(path), str(path).casefold(), name, ".mp4", 1, 10, scan_id
        )
    repo.commit()
    return repo, scan_id, root_id


def test_exact_matching_releases_the_lock_before_hashing(tmp_path: Path) -> None:
    repo, scan_id, _root_id = _seed_files(tmp_path)
    try:
        service = ExactMatchService(repo)
        seen: list[bool] = []

        def fake_hash(file_row: dict[str, Any], result: Any, token: Any = None) -> None:
            seen.append(repo.conn.in_transaction)
            return None

        service._hash_file = fake_hash  # type: ignore[method-assign]

        service.find_exact_duplicates(scan_id)

        assert seen == [False, False]
        assert not repo.conn.in_transaction
    finally:
        repo.close()


def test_perceptual_matching_releases_the_lock_before_extraction(tmp_path: Path) -> None:
    repo, scan_id, _root_id = _seed_files(tmp_path)
    try:
        service = PerceptualMatchService(repo, MatchingConfig())
        files = [
            {
                "id": 1,
                "original_path": str(tmp_path / "a.mp4"),
                "normalized_path_key": str(tmp_path / "a.mp4").casefold(),
                "_duration": 600.0,
            },
            {
                "id": 2,
                "original_path": str(tmp_path / "b.mp4"),
                "normalized_path_key": str(tmp_path / "b.mp4").casefold(),
                "_duration": 600.0,
            },
        ]
        seen: list[bool] = []

        def fake_signatures(*args: Any, **kwargs: Any) -> dict[int, Any]:
            seen.append(repo.conn.in_transaction)
            return {}

        def fake_head_bags(*args: Any, **kwargs: Any) -> dict[int, Any]:
            seen.append(repo.conn.in_transaction)
            return {}

        service._eligible_files = lambda *a, **k: files  # type: ignore[method-assign]
        service._exact_pair_map = lambda *a, **k: {}  # type: ignore[method-assign]
        service._ensure_signatures = fake_signatures  # type: ignore[method-assign]
        service._ensure_head_bags = fake_head_bags  # type: ignore[method-assign]

        service.find_perceptual_duplicates(scan_id)

        assert seen == [False, False]
        assert not repo.conn.in_transaction
    finally:
        repo.close()
