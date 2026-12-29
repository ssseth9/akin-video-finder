"""A failing file processing step rolls back only that file."""

from __future__ import annotations

from pathlib import Path

from akin_video_finder.application.scan_service import RootScanStats, ScanService
from akin_video_finder.configuration.models import Config, DatabaseConfig, RootConfig
from akin_video_finder.core.models import DiscoveredFile
from akin_video_finder.persistence.repository import DatabaseRepository


def test_savepoint_rolls_back_failed_file_and_keeps_next(tmp_path: Path) -> None:
    repo = DatabaseRepository(tmp_path / "v.db")
    try:
        scan_id = repo.create_scan("0.4.2")
        root_id = repo.get_or_create_root(str(tmp_path), str(tmp_path).casefold())
        repo.commit()
        config = Config(
            roots=[RootConfig(path=str(tmp_path))],
            database=DatabaseConfig(path=str(tmp_path / "v.db")),
        )
        service = ScanService(config, repo)
        files = [
            DiscoveredFile(
                root_id=root_id,
                original_path=str(tmp_path / f"f{i}.mp4"),
                normalized_path_key=str(tmp_path / f"f{i}.mp4").casefold(),
                file_name=f"f{i}.mp4",
                extension=".mp4",
                size=1,
                mtime_ns=1,
            )
            for i in range(2)
        ]
        calls = 0

        def fake_process(scan_id_arg, root_id_arg, discovered, previous, probe):
            nonlocal calls
            calls += 1
            repo.create_file(
                root_id=root_id_arg,
                original_path=discovered.original_path,
                normalized_path_key=discovered.normalized_path_key,
                file_name=discovered.file_name,
                extension=discovered.extension,
                size=discovered.size,
                mtime_ns=discovered.mtime_ns,
                scan_id=scan_id_arg,
            )
            if calls == 1:
                raise RuntimeError("boom")
            return {"present": 1, "missing": 0, "error": 0, "cache_hit": 0}

        service._process_file = fake_process  # type: ignore[method-assign]
        service._needs_probe = lambda *args, **kwargs: False  # type: ignore[method-assign]

        stats = service._process_files(scan_id, root_id, files, str(tmp_path))

        assert stats.present_files == 1
        assert calls == 2
        rows = repo.get_files_for_root(root_id)
        assert [row["file_name"] for row in rows] == ["f1.mp4"]
        assert not repo.conn.in_transaction
    finally:
        repo.close()


def test_scan_commits_before_slow_work(tmp_path: Path) -> None:
    """The scan row and root state must not keep the writer lock during discovery."""
    repo = DatabaseRepository(tmp_path / "v.db")
    try:
        root = tmp_path / "root"
        root.mkdir()
        config = Config(
            roots=[RootConfig(path=str(root))],
            database=DatabaseConfig(path=str(tmp_path / "v.db")),
        )
        service = ScanService(config, repo)
        seen: list[bool] = []

        def fake_scan_root(scan_id, root_config):
            seen.append(repo.conn.in_transaction)
            return RootScanStats()

        def fake_process_files(scan_id, root_id, discovered, *args, **kwargs):
            seen.append(repo.conn.in_transaction)
            return RootScanStats()

        service._scan_root = fake_scan_root  # type: ignore[method-assign]
        service._process_files = fake_process_files  # type: ignore[method-assign]

        result = service.scan()
        assert result["status"] == "completed"
        assert seen == [False]

        # And the root's own state is committed before file processing starts.
        scan_id = repo.create_scan("0.4.2")
        repo.commit()
        repo.get_or_create_root(str(root), str(root).casefold())
        repo.commit()
        service._scan_root(scan_id, config.roots[0])
        assert seen == [False, False]
    finally:
        repo.close()
