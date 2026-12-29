"""CLI diagnostics and scan preflight for FFmpeg and FFprobe."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from akin_video_finder.cli import main as cli_main
from akin_video_finder.cli.main import app
from akin_video_finder.infrastructure.video_tools import ToolStatus, VideoToolHealth


def _write_config(tmp_path: Path, *, missing_tools: bool = True, enabled: bool = True) -> Path:
    db_path = tmp_path / "scan.db"
    root_path = tmp_path / "videos"
    root_path.mkdir(exist_ok=True)
    ffmpeg = tmp_path / "missing-ffmpeg.exe" if missing_tools else tmp_path / "ffmpeg.exe"
    ffprobe = tmp_path / "missing-ffprobe.exe" if missing_tools else tmp_path / "ffprobe.exe"
    if not missing_tools:
        ffmpeg.write_bytes(b"fake")
        ffprobe.write_bytes(b"fake")
    config = tmp_path / "config.toml"
    config.write_text(
        f"""[[roots]]
path = {root_path.as_posix()!r}

[database]
path = {db_path.as_posix()!r}

[reporting]
output_directory = {(tmp_path / "reports").as_posix()!r}

[ffprobe]
executable_path = {ffprobe.as_posix()!r}

[matching]
enabled = {"true" if enabled else "false"}
ffmpeg_path = {ffmpeg.as_posix()!r}
""",
        encoding="utf-8",
    )
    return config


def test_doctor_reports_missing_tools_with_fix_and_exits_nonzero(tmp_path: Path) -> None:
    config = _write_config(tmp_path)

    result = CliRunner().invoke(app, ["doctor", "--config", str(config)])

    assert result.exit_code == 1
    assert "FFprobe not found" in result.output
    assert "FFmpeg not found" in result.output
    assert "winget install --id Gyan.FFmpeg -e" in result.output


def test_doctor_uses_the_configured_ffmpeg_path(tmp_path: Path, monkeypatch) -> None:
    config = _write_config(tmp_path, missing_tools=False)
    monkeypatch.setattr(
        cli_main,
        "tool_version",
        lambda path, kind, timeout_seconds=5.0: f"{kind} version 7.1",
    )

    result = CliRunner().invoke(app, ["doctor", "--config", str(config)])

    assert result.exit_code == 0
    assert "FFmpeg found:" in result.output
    assert "ffmpeg.exe" in result.output
    assert "FFprobe found:" in result.output


def test_doctor_warns_but_succeeds_when_only_optional_ffmpeg_is_missing(
    tmp_path: Path, monkeypatch
) -> None:
    config = _write_config(tmp_path, missing_tools=True, enabled=False)
    health = VideoToolHealth(
        ffmpeg=ToolStatus("ffmpeg", "missing-ffmpeg.exe", None),
        ffprobe=ToolStatus("ffprobe", "found-ffprobe.exe", "C:/tools/ffprobe.exe"),
    )
    monkeypatch.setattr(cli_main, "check_video_tools", lambda cfg: health)
    monkeypatch.setattr(
        cli_main,
        "tool_version",
        lambda path, kind, timeout_seconds=5.0: "ffprobe version 7.1",
    )

    result = CliRunner().invoke(app, ["doctor", "--config", str(config)])

    assert result.exit_code == 0
    assert "[WARN] FFmpeg not found" in result.output


def test_scan_refuses_missing_tools_before_creating_database(tmp_path: Path) -> None:
    config = _write_config(tmp_path)

    result = CliRunner().invoke(app, ["scan", "--config", str(config)])

    assert result.exit_code == 1
    assert "Cannot scan: FFprobe was not found" in result.output
    assert "Cannot scan: FFmpeg was not found" in result.output
    assert "winget install --id Gyan.FFmpeg -e" in result.output
    assert not (tmp_path / "scan.db").exists()
