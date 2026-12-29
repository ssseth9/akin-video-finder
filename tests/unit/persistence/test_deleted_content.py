"""Removed-content memory only remembers content that actually left."""

from datetime import UTC, datetime
from pathlib import Path

from akin_video_finder.persistence.repository import DatabaseRepository


def _add_file(repo: DatabaseRepository, root_id: int, scan_id: int, name: str) -> int:
    return repo.create_file(
        root_id=root_id,
        original_path=str(Path("C:/videos") / name),
        normalized_path_key=f"c:/videos/{name}",
        file_name=name,
        extension=".mp4",
        size=100,
        mtime_ns=1,
        scan_id=scan_id,
    )


def _add_signature(repo: DatabaseRepository, file_id: int, content_key: str) -> None:
    repo.conn.execute(
        """
        INSERT INTO content_signatures (
            file_id, algorithm_version, frame_count, timestamps, frames,
            hashes, content_key, file_size, mtime_ns, computed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            file_id,
            "content-v1",
            4,
            "[]",
            b"frames",
            b"hashes",
            content_key,
            100,
            1,
            datetime.now(UTC).isoformat(),
        ),
    )


def test_a_surviving_copy_prevents_removed_content_memory(tmp_path: Path) -> None:
    with DatabaseRepository(tmp_path / "v.db") as repo:
        root_id = repo.get_or_create_root(str(tmp_path), str(tmp_path).casefold())
        scan_id = repo.create_scan("0.3.1")
        first = _add_file(repo, root_id, scan_id, "a.mp4")
        second = _add_file(repo, root_id, scan_id, "b.mp4")
        _add_signature(repo, first, "same-content-key")
        _add_signature(repo, second, "same-content-key")
        repo.mark_file_missing(first, scan_id)
        repo.commit()

        # The keeper still has the same content, so this is not removed
        # content that should be remembered.
        assert repo.remember_deleted_content(first) is False
        assert repo.get_deleted_content_count() == 0

        repo.mark_file_missing(second, scan_id)
        repo.commit()

        assert repo.remember_deleted_content(second) is True
        assert repo.get_deleted_content_keys() == {"same-content-key"}
        assert repo.get_deleted_content_count() == 1

        assert repo.clear_deleted_content() == 1
        assert repo.get_deleted_content_count() == 0


def test_remembered_content_is_cleared_when_a_file_returns(tmp_path: Path) -> None:
    with DatabaseRepository(tmp_path / "v.db") as repo:
        root_id = repo.get_or_create_root(str(tmp_path), str(tmp_path).casefold())
        scan_id = repo.create_scan("0.3.1")
        first = _add_file(repo, root_id, scan_id, "a.mp4")
        second = _add_file(repo, root_id, scan_id, "b.mp4")
        _add_signature(repo, first, "same-content-key")
        _add_signature(repo, second, "same-content-key")
        repo.mark_file_missing(first, scan_id)
        repo.mark_file_missing(second, scan_id)
        repo.commit()
        assert repo.remember_deleted_content(second) is True
        assert repo.get_deleted_content_count() == 1

        repo.forget_deleted_content(second)
        assert repo.get_deleted_content_count() == 0


def test_exact_hash_survivor_blocks_removed_content_memory(tmp_path: Path) -> None:
    with DatabaseRepository(tmp_path / "v.db") as repo:
        root_id = repo.get_or_create_root(str(tmp_path), str(tmp_path).casefold())
        scan_id = repo.create_scan("0.3.1")
        first = _add_file(repo, root_id, scan_id, "a.mp4")
        second = _add_file(repo, root_id, scan_id, "b.mp4")
        now = datetime.now(UTC).isoformat()
        for file_id in (first, second):
            repo.conn.execute(
                "INSERT INTO exact_hashes (file_id, sha256, file_size, mtime_ns,"
                " algorithm_version, computed_at) VALUES (?, ?, ?, ?, ?, ?)",
                (file_id, "same-sha", 100, 1, "sha256-v1", now),
            )
            _add_signature(repo, file_id, f"content-{file_id}")
        repo.mark_file_missing(first, scan_id)
        repo.commit()

        assert repo.remember_deleted_content(first) is False
        assert repo.get_deleted_content_count() == 0
