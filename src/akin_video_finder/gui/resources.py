"""Paths, icons, and build metadata for the packaged GUI."""

import subprocess
import sys
from pathlib import Path

from PySide6.QtGui import QIcon


def _resource_path(*parts: str) -> Path:
    """A file shipped with the app, wherever it is running from.

    PyInstaller unpacks bundled data under ``sys._MEIPASS``; a source
    checkout keeps the same tree at the repository root.
    """
    bundle = getattr(sys, "_MEIPASS", None)
    base = Path(bundle) if bundle else Path(__file__).resolve().parents[3]
    return base.joinpath(*parts)


def _app_icon() -> QIcon:
    """The window, taskbar and title-bar icon, in every size the file holds."""
    return QIcon(str(_resource_path("resources", "icons", "akin-video-finder.ico")))


def _build_id() -> str:
    """Git short hash for the title bar, or '' when unavailable."""
    bundled = _resource_path("resources", "build-info.txt")
    try:
        if bundled.is_file():
            build = bundled.read_text(encoding="utf-8").strip()
            if build:
                return build
    except OSError:
        pass
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            cwd=Path(__file__).resolve().parents[3],
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""
