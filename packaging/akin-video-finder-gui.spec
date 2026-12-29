# PyInstaller spec for the double-clickable GUI build:
#   pyinstaller packaging/akin-video-finder-gui.spec --clean
# Produces dist/akin-video-finder-gui.exe — a windowed app that needs no
# console and no --config flag. See docs/packaging.md.

import subprocess
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

# Resolve every path from the repository root, not the caller's cwd.
_repo = Path(SPECPATH).resolve().parent
_packaging = _repo / "packaging"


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


# Bundled ffmpeg/ffprobe — drop the binaries into packaging/bin/ before
# building; the app prefers them over PATH (see loader._resolve_tool)
_bin = _packaging / "bin"
binaries = [
    (str(_bin / f"{t}.exe"), "bin")
    for t in ("ffmpeg", "ffprobe")
    if (_bin / f"{t}.exe").exists()
]

# The window/taskbar icon. Embedded in the exe (so Explorer draws it) and
# also unpacked as data, so QIcon can pick the size the title bar asks for.
_icon = _repo / "resources" / "icons" / "akin-video-finder.ico"
# The scan-completion chime plays through winsound, so it ships beside the
# exe rather than being generated at runtime on every launch.
_sound = _repo / "resources" / "sounds" / "scan-complete.wav"

# The frozen exe has no git checkout beside it, so the title-bar build hash
# has to be captured here, at build time, and unpacked with the data files.
datas = [(str(_icon), "resources/icons"), (str(_sound), "resources/sounds")]
_build_hash = _build_hash()
if _build_hash:
    _build_info = _repo / "build" / "build-info.txt"
    _build_info.parent.mkdir(parents=True, exist_ok=True)
    _build_info.write_text(_build_hash + "\n", encoding="utf-8")
    datas.append((str(_build_info), "resources"))

a = Analysis(
    [str(_repo / "src" / "akin_video_finder" / "gui_entry.py")],
    pathex=[str(_repo / "src")],
    binaries=binaries,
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
    name="akin-video-finder-gui",
    icon=str(_icon),
    console=False,
    upx=False,
)
