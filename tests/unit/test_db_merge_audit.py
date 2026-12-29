"""Database merge copies every table and schema column."""

from __future__ import annotations

from pathlib import Path

from akin_video_finder.maintenance.db_merge import merge_databases
from akin_video_finder.persistence.repository import DatabaseRepository


def _seed(path: Path, version: str) -> tuple[int, int, int, int]:
    repo = DatabaseRepository(path)
    try:
        scan_id = repo.create_scan(version)
        root_id = repo.get_or_create_root(str(path.parent), str(path.parent).casefold())
        first = repo.create_file(
            root_id,
            str(path.parent / "a.mp4"),
            str(path.parent / "a.mp4").casefold(),
            "a.mp4",
            ".mp4",
            1,
            1,
            scan_id,
        )
        second = repo.create_file(
            root_id,
            str(path.parent / "b.mp4"),
            str(path.parent / "b.mp4").casefold(),
            "b.mp4",
            ".mp4",
            1,
            1,
            scan_id,
        )
        repo.commit()
        return scan_id, root_id, first, second
    finally:
        repo.close()


def test_merge_copies_new_tables_and_dismissal_reason(tmp_path: Path) -> None:
    source = tmp_path / "source.db"
    target = tmp_path / "target.db"
    _, _, first, _ = _seed(source, "0.4.2")
    _seed(target, "0.4.1")
    repo = DatabaseRepository(source)
    try:
        repo.conn.execute(
            "INSERT INTO audio_fingerprints (file_id, algorithm_version, window_count,"
            " bands, signature, file_size, mtime_ns, computed_at)"
            " VALUES (?, 'a', 1, 4, ?, 1, 1, 'now')",
            (first, b"sig"),
        )
        repo.conn.execute(
            "INSERT INTO head_bags (file_id, algorithm_version, window_seconds,"
            " frame_count, hashes, file_size, mtime_ns, computed_at)"
            " VALUES (?, 'h', 90, 1, ?, 1, 1, 'now')",
            (first, b"bag"),
        )
        repo.conn.execute(
            "INSERT INTO deleted_content (content_key, sha256, source_path, file_size, removed_at)"
            " VALUES ('key', 'sha', 'a.mp4', 1, 'now')"
        )
        repo.conn.execute(
            "INSERT INTO dismissed_pairs (key_a, key_b, created_at, reason)"
            " VALUES (?, ?, 'now', 'false_positive')",
            ("a", "b"),
        )
        repo.commit()
    finally:
        repo.close()

    stats = merge_databases(source, target)

    assert stats["dismissed_pairs_imported"] == 1
    repo = DatabaseRepository(target)
    try:
        assert repo.conn.execute("SELECT COUNT(*) FROM audio_fingerprints").fetchone()[0] == 1
        assert repo.conn.execute("SELECT COUNT(*) FROM head_bags").fetchone()[0] == 1
        assert repo.conn.execute("SELECT COUNT(*) FROM deleted_content").fetchone()[0] == 1
        reason = repo.conn.execute("SELECT reason FROM dismissed_pairs").fetchone()["reason"]
        assert reason == "false_positive"
        assert repo.conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 2
    finally:
        repo.close()
