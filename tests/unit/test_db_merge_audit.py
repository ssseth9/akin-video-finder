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


def test_merge_copies_remapped_history_tables(tmp_path: Path) -> None:
    source = tmp_path / "source.db"
    target = tmp_path / "target.db"
    scan_id, root_id, first, second = _seed(source, "0.4.2")
    _seed(target, "0.4.1")
    repo = DatabaseRepository(source)
    try:
        repo.conn.execute(
            "INSERT INTO root_scan_states (scan_id, root_id, availability,"
            " discovery_completed, error_message, start_time, end_time)"
            " VALUES (?, ?, 'available', 1, 'warn', 't0', 't1')",
            (scan_id, root_id),
        )
        repo.conn.execute(
            "INSERT INTO pair_comparisons (scan_id, file_a_id, file_b_id,"
            " algorithm_version, classification, match_fraction,"
            " mean_frame_distance, frames_compared, duration_difference,"
            " evidence, created_at)"
            " VALUES (?, ?, ?, 'v1', 'VERY_LIKELY', 0.9, 0.05, 88, 1.0, '{}', 't2')",
            (scan_id, first, second),
        )
        cur = repo.conn.execute(
            "INSERT INTO duplicate_groups (group_type, scan_id, created_at, analysis)"
            " VALUES ('exact', ?, 't3', '{}')",
            (scan_id,),
        )
        group_id = cur.lastrowid
        repo.conn.execute(
            "INSERT INTO duplicate_group_members (group_id, file_id) VALUES (?, ?)",
            (group_id, first),
        )
        repo.conn.execute(
            "INSERT INTO review_decisions (file_id, scan_id, decision, decided_at)"
            " VALUES (?, ?, 'keep', 't4')",
            (first, scan_id),
        )
        repo.conn.execute(
            "INSERT INTO file_actions (file_id, scan_id, action, source_path,"
            " quarantine_path, status, executed_at, restored_at, error)"
            " VALUES (?, ?, 'quarantine', 'a.mp4', 'q/a.mp4', 'executed', 't5', NULL, NULL)",
            (first, scan_id),
        )
        repo.conn.execute(
            "INSERT INTO dismissed_groups (group_key, member_count, created_at)"
            " VALUES ('a|b', 2, 't6')"
        )
        repo.commit()
    finally:
        repo.close()

    stats = merge_databases(source, target)

    assert stats["root_states"] == 1
    assert stats["comparisons_imported"] == 1
    assert stats["groups_imported"] == 1
    assert stats["group_members_imported"] == 1
    assert stats["decisions_imported"] == 1
    assert stats["actions_imported"] == 1
    assert stats["dismissed_groups_imported"] == 1

    repo = DatabaseRepository(target)
    try:
        file_id = repo.conn.execute(
            "SELECT id FROM files WHERE normalized_path_key = ?",
            (str(tmp_path / "a.mp4").casefold(),),
        ).fetchone()["id"]
        target_scan = repo.conn.execute(
            "SELECT id FROM scan_runs WHERE application_version = '0.4.2'"
        ).fetchone()["id"]
        state = repo.conn.execute(
            "SELECT * FROM root_scan_states WHERE scan_id = ?", (target_scan,)
        ).fetchone()
        assert state["error_message"] == "warn"
        comparison = repo.conn.execute(
            "SELECT * FROM pair_comparisons WHERE scan_id = ?", (target_scan,)
        ).fetchone()
        assert comparison["file_a_id"] == file_id
        assert comparison["file_b_id"] != file_id
        assert comparison["classification"] == "VERY_LIKELY"
        member = repo.conn.execute("SELECT * FROM duplicate_group_members").fetchone()
        group = repo.conn.execute("SELECT * FROM duplicate_groups").fetchone()
        assert member["file_id"] == file_id
        assert member["group_id"] == group["id"]
        decision = repo.conn.execute("SELECT * FROM review_decisions").fetchone()
        assert decision["file_id"] == file_id
        assert decision["decision"] == "keep"
        action = repo.conn.execute("SELECT * FROM file_actions").fetchone()
        assert action["file_id"] == file_id
        assert action["source_path"] == "a.mp4"
        dismissed = repo.conn.execute(
            "SELECT * FROM dismissed_groups WHERE group_key = 'a|b'"
        ).fetchone()
        assert dismissed["member_count"] == 2
    finally:
        repo.close()
