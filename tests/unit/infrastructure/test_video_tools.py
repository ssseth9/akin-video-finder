"""Tests for FFmpeg/FFprobe detection, discovery, and winget repair helpers."""

from __future__ import annotations

import subprocess
from pathlib import Path

from akin_video_finder.configuration.models import (
    Config,
    FFprobeConfig,
    MatchingConfig,
    RootConfig,
)
from akin_video_finder.infrastructure import video_tools
from akin_video_finder.infrastructure.video_tools import (
    ToolStatus,
    VideoToolHealth,
    check_video_tools,
    discover_video_tools,
    find_tool_in_folder,
    install_ffmpeg_with_winget,
    resolve_tool_path,
    validate_tool,
    winget_install_args,
)


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fake")
    return path


def test_check_video_tools_resolves_explicit_paths(tmp_path: Path) -> None:
    ffmpeg = _touch(tmp_path / "ffmpeg.exe")
    ffprobe = _touch(tmp_path / "ffprobe.exe")
    cfg = Config(
        roots=[RootConfig(path=str(tmp_path))],
        ffprobe=FFprobeConfig(executable_path=str(ffprobe)),
        matching=MatchingConfig(ffmpeg_path=str(ffmpeg)),
    )

    health = check_video_tools(cfg)

    assert health.all_found
    assert health.ffmpeg.resolved == str(ffmpeg.resolve())
    assert health.ffprobe.resolved == str(ffprobe.resolve())
    assert health.missing_kinds == ()
    assert not health.blocks_scan(matching_enabled=True)


def test_missing_tools_name_themselves_and_gate_scans(tmp_path: Path) -> None:
    cfg = Config(
        roots=[RootConfig(path=str(tmp_path))],
        ffprobe=FFprobeConfig(executable_path=str(tmp_path / "missing-ffprobe.exe")),
        matching=MatchingConfig(ffmpeg_path=str(tmp_path / "missing-ffmpeg.exe")),
    )

    health = check_video_tools(cfg)

    assert health.missing_kinds == ("ffprobe", "ffmpeg")
    assert health.missing_names == ("FFprobe", "FFmpeg")
    assert health.missing_for_scan(matching_enabled=True) == ("ffprobe", "ffmpeg")
    assert health.missing_for_scan(matching_enabled=False) == ("ffprobe",)
    assert health.blocks_scan(matching_enabled=True)
    assert health.blocks_scan(matching_enabled=False)


def test_only_missing_ffmpeg_does_not_block_exact_only_scan() -> None:
    health = VideoToolHealth(
        ffmpeg=ToolStatus("ffmpeg", "ffmpeg", None),
        ffprobe=ToolStatus("ffprobe", "ffprobe", "C:/tools/ffprobe.exe"),
    )

    assert health.blocks_scan(matching_enabled=True)
    assert not health.blocks_scan(matching_enabled=False)
    assert health.missing_names == ("FFmpeg",)


def test_resolve_tool_path_rejects_missing_absolute_path(tmp_path: Path) -> None:
    missing = tmp_path / "nope" / "ffmpeg.exe"

    assert resolve_tool_path(str(missing)) is None
    assert resolve_tool_path("") is None


def test_resolve_tool_path_uses_which_for_bare_name(monkeypatch) -> None:
    monkeypatch.setattr(video_tools.shutil, "which", lambda name: r"C:\tools\ffmpeg.exe")

    assert resolve_tool_path("ffmpeg") == r"C:\tools\ffmpeg.exe"


def test_discovery_finds_pair_in_winget_links(tmp_path: Path, monkeypatch) -> None:
    ffmpeg = _touch(tmp_path / "Microsoft" / "WinGet" / "Links" / "ffmpeg.exe")
    ffprobe = _touch(tmp_path / "Microsoft" / "WinGet" / "Links" / "ffprobe.exe")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(video_tools, "_which_tool", lambda kind: None)
    monkeypatch.setattr(video_tools, "_path_entries", lambda: [])

    health = discover_video_tools(include_package_search=False)

    assert health.ffmpeg.resolved == str(ffmpeg)
    assert health.ffprobe.resolved == str(ffprobe)
    assert health.all_found


def test_discovery_finds_missing_sibling_in_same_folder(tmp_path: Path, monkeypatch) -> None:
    ffmpeg = _touch(tmp_path / "ffmpeg.exe")
    ffprobe = _touch(tmp_path / "ffprobe.exe")
    monkeypatch.setattr(
        video_tools,
        "_which_tool",
        lambda kind: str(ffmpeg) if kind == "ffmpeg" else None,
    )
    monkeypatch.setattr(video_tools, "_path_entries", lambda: [])
    monkeypatch.delenv("LOCALAPPDATA", raising=False)

    health = discover_video_tools(include_package_search=False)

    assert health.ffmpeg.resolved == str(ffmpeg)
    assert health.ffprobe.resolved == str(ffprobe)


def test_find_tool_in_folder_reports_only_direct_children(tmp_path: Path) -> None:
    ffmpeg = _touch(tmp_path / "ffmpeg.exe")

    assert find_tool_in_folder(tmp_path, "ffmpeg") == str(ffmpeg)
    assert find_tool_in_folder(tmp_path, "ffprobe") is None
    assert find_tool_in_folder(tmp_path / "missing", "ffmpeg") is None


def test_validate_tool_requires_expected_name_in_version_output(
    tmp_path: Path, monkeypatch
) -> None:
    tool = _touch(tmp_path / "ffmpeg.exe")

    def good_run(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], 0, "ffmpeg version 7.1\n", "")

    monkeypatch.setattr(video_tools.subprocess, "run", good_run)
    assert validate_tool(str(tool), "ffmpeg")
    assert not validate_tool(str(tool), "ffprobe")

    def bad_run(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], 1, "", "boom")

    monkeypatch.setattr(video_tools.subprocess, "run", bad_run)
    assert not validate_tool(str(tool), "ffmpeg")


def test_winget_arguments_are_non_interactive_and_accept_agreements() -> None:
    args = winget_install_args()

    assert args[:4] == ["install", "--id", "Gyan.FFmpeg", "-e"]
    assert "--accept-package-agreements" in args
    assert "--accept-source-agreements" in args
    assert "--disable-interactivity" in args


def test_install_reports_missing_winget(monkeypatch) -> None:
    monkeypatch.setattr(video_tools, "winget_executable", lambda: None)

    ok, message = install_ffmpeg_with_winget()

    assert not ok
    assert "winget" in message


def test_install_runs_winget_without_shell(monkeypatch) -> None:
    calls: list[tuple[list[str], dict]] = []

    class FakeProcess:
        returncode = 0

        def __init__(self, argv, **kwargs):
            calls.append((list(argv), dict(kwargs)))

        def poll(self):
            return 0

        def communicate(self):
            return ("installed", "")

    monkeypatch.setattr(video_tools, "winget_executable", lambda: r"C:\winget.exe")
    monkeypatch.setattr(video_tools.subprocess, "Popen", FakeProcess)

    ok, output = install_ffmpeg_with_winget()

    assert ok
    assert output == "installed"
    argv, kwargs = calls[0]
    assert argv[0] == r"C:\winget.exe"
    assert argv[1:] == winget_install_args()
    assert "shell" not in kwargs
