# PyInstaller spec — build with:
#   pyinstaller packaging/akin-video-finder.spec --clean
# Produces dist/akin-video-finder.exe (console build — serves both the CLI and
# `akin-video-finder gui`). See docs/packaging.md for ffmpeg notes.

import subprocess
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

_repo = Path(SPECPATH).resolve().parent
_repo_src = _repo / "src"


def _build_hash():
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=_repo,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


# The GUI can be launched from this exe too, so it carries the icon and
# unpacks it for QIcon the same way the GUI build does
_icon = _repo / "resources" / "icons" / "akin-video-finder.ico"
datas = [(str(_icon), "resources/icons")]
_build_hash = _build_hash()
if _build_hash:
    _build_info = _repo / "build" / "build-info.txt"
    _build_info.parent.mkdir(parents=True, exist_ok=True)
    _build_info.write_text(_build_hash + "\n", encoding="utf-8")
    datas.append((str(_build_info), "resources"))

a = Analysis(
    [str(_repo_src / "akin_video_finder" / "__main__.py")],
    pathex=[str(_repo_src)],
    binaries=[],
    datas=datas,
    hiddenimports=collect_submodules("akin_video_finder"),
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="akin-video-finder",
    icon=str(_icon),
    console=True,
    upx=False,
)
