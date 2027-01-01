"""Shared test setup for GUI tests.

The review window checks for FFmpeg and FFprobe when it opens. Tests that are
not about tool setup should not depend on what happens to be installed on the
machine running the suite, so the shared checker reports a healthy pair by
default. Tool-setup tests override these names in their own test body.
"""

from __future__ import annotations

import pytest

from akin_video_finder.infrastructure.video_tools import ToolStatus, VideoToolHealth


@pytest.fixture(autouse=True)
def healthy_video_tools(monkeypatch):
    from akin_video_finder.gui import tools_page

    healthy = VideoToolHealth(
        ffmpeg=ToolStatus("ffmpeg", "ffmpeg.exe", "C:/tools/ffmpeg.exe"),
        ffprobe=ToolStatus("ffprobe", "ffprobe.exe", "C:/tools/ffprobe.exe"),
    )
    monkeypatch.setattr(tools_page, "check_video_tools", lambda config=None: healthy)
    monkeypatch.setattr(tools_page, "discover_video_tools", lambda **kwargs: healthy)
    monkeypatch.setattr(tools_page, "validate_tool", lambda path, kind, timeout_seconds=5.0: True)
    return healthy
