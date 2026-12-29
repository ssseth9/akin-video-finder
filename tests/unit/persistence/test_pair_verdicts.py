"""A stored pair verdict is reusable only while both file identities match."""

from pathlib import Path

from akin_video_finder.persistence.repository import DatabaseRepository


def _files(repo: DatabaseRepository, tmp_path: Path) -> tuple[int, int]:
    root_id = repo.get_or_create_root(str(tmp_path), str(tmp_path).casefold())
    scan_id = repo.create_scan("0.3.1")
    first = repo.create_file(
        root_id=root_id,
        original_path=str(tmp_path / "a.mp4"),
        normalized_path_key="a.mp4",
        file_name="a.mp4",
        extension=".mp4",
        size=100,
        mtime_ns=1,
        scan_id=scan_id,
    )
    second = repo.create_file(
        root_id=root_id,
        original_path=str(tmp_path / "b.mp4"),
        normalized_path_key="b.mp4",
        file_name="b.mp4",
        extension=".mp4",
        size=200,
        mtime_ns=2,
        scan_id=scan_id,
    )
    return first, second


def test_a_matching_verdict_is_returned(tmp_path: Path) -> None:
    with DatabaseRepository(tmp_path / "v.db") as repo:
        first, second = _files(repo, tmp_path)
        repo.upsert_pair_verdict(
            first,
            second,
            "algo-1",
            "config-1",
            False,
            "VERY_LIKELY",
            0.95,
            0.01,
            50,
            2.0,
            "{}",
            100,
            1,
            200,
            2,
        )
        verdict = repo.get_pair_verdict(first, second, "algo-1", "config-1", False, 100, 1, 200, 2)
        assert verdict is not None
        assert verdict["classification"] == "VERY_LIKELY"


def test_a_changed_file_drops_the_verdict(tmp_path: Path) -> None:
    with DatabaseRepository(tmp_path / "v.db") as repo:
        first, second = _files(repo, tmp_path)
        repo.upsert_pair_verdict(
            first,
            second,
            "algo-1",
            "config-1",
            False,
            "VERY_LIKELY",
            0.95,
            0.01,
            50,
            2.0,
            "{}",
            100,
            1,
            200,
            2,
        )
        assert (
            repo.get_pair_verdict(first, second, "algo-1", "config-1", False, 101, 1, 200, 2)
            is None
        )
        assert (
            repo.get_pair_verdict(first, second, "algo-1", "config-1", False, 100, 1, 200, 2)
            is None
        )


def test_a_changed_algorithm_or_settings_misses(tmp_path: Path) -> None:
    with DatabaseRepository(tmp_path / "v.db") as repo:
        first, second = _files(repo, tmp_path)
        repo.upsert_pair_verdict(
            first,
            second,
            "algo-1",
            "config-1",
            False,
            "VERY_LIKELY",
            0.95,
            0.01,
            50,
            2.0,
            "{}",
            100,
            1,
            200,
            2,
        )
        assert (
            repo.get_pair_verdict(first, second, "algo-2", "config-1", False, 100, 1, 200, 2)
            is None
        )
        assert (
            repo.get_pair_verdict(first, second, "algo-1", "config-2", False, 100, 1, 200, 2)
            is None
        )
