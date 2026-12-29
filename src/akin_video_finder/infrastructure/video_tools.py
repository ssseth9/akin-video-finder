"""Detection, discovery, and installation helpers for FFmpeg and FFprobe."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from akin_video_finder.configuration.models import Config

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_TOOL_DISPLAY_NAMES = {
    "ffmpeg": "FFmpeg",
    "ffprobe": "FFprobe",
}

_WINGET_ARGS = [
    "install",
    "--id",
    "Gyan.FFmpeg",
    "-e",
    "--source",
    "winget",
    "--accept-package-agreements",
    "--accept-source-agreements",
    "--disable-interactivity",
]


@dataclass(frozen=True)
class ToolStatus:
    """Where one external video tool was looked up and whether it was found."""

    kind: str
    configured: str
    resolved: str | None

    @property
    def found(self) -> bool:
        return self.resolved is not None

    @property
    def display_name(self) -> str:
        return display_name(self.kind)


@dataclass(frozen=True)
class VideoToolHealth:
    """Current state of both external tools used by a scan and previews."""

    ffmpeg: ToolStatus
    ffprobe: ToolStatus

    @property
    def all_found(self) -> bool:
        return self.ffmpeg.found and self.ffprobe.found

    @property
    def missing_kinds(self) -> tuple[str, ...]:
        missing: list[str] = []
        if not self.ffprobe.found:
            missing.append("ffprobe")
        if not self.ffmpeg.found:
            missing.append("ffmpeg")
        return tuple(missing)

    @property
    def missing_names(self) -> tuple[str, ...]:
        return tuple(display_name(kind) for kind in self.missing_kinds)

    @property
    def any_missing(self) -> bool:
        return bool(self.missing_kinds)

    def missing_for_scan(self, matching_enabled: bool) -> tuple[str, ...]:
        """Return tool kinds that must be present before a scan can start."""
        required = ("ffprobe", "ffmpeg") if matching_enabled else ("ffprobe",)
        return tuple(kind for kind in required if not self._status(kind).found)

    def blocks_scan(self, matching_enabled: bool) -> bool:
        return bool(self.missing_for_scan(matching_enabled))

    def _status(self, kind: str) -> ToolStatus:
        return self.ffmpeg if kind == "ffmpeg" else self.ffprobe

    def status_for(self, kind: str) -> ToolStatus:
        """Return the status for a tool kind."""
        return self._status(kind)


def display_name(kind: str) -> str:
    """Human name for a tool kind used in notices and errors."""
    return _TOOL_DISPLAY_NAMES.get(kind, kind)


def resolve_tool_path(configured: str) -> str | None:
    """Resolve a configured executable path or a bare command name."""
    if not configured:
        return None
    path = Path(configured)
    try:
        if path.is_file():
            return str(path.resolve())
    except OSError:
        return None
    if path.is_absolute() or os.sep in configured or (os.altsep and os.altsep in configured):
        return None
    found = shutil.which(configured)
    return found or None


def check_video_tools(
    config: Config | None = None,
    *,
    ffmpeg_path: str | None = None,
    ffprobe_path: str | None = None,
) -> VideoToolHealth:
    """Check whether FFmpeg and FFprobe can be resolved.

    A single ``Config`` can be passed, or explicit settings for callers that do
    not need a full configuration object.
    """
    if config is not None:
        ffmpeg_configured = config.matching.ffmpeg_path
        ffprobe_configured = config.ffprobe.executable_path
    else:
        ffmpeg_configured = ffmpeg_path or "ffmpeg"
        ffprobe_configured = ffprobe_path or "ffprobe"
    return VideoToolHealth(
        ffmpeg=ToolStatus(
            kind="ffmpeg",
            configured=ffmpeg_configured,
            resolved=resolve_tool_path(ffmpeg_configured),
        ),
        ffprobe=ToolStatus(
            kind="ffprobe",
            configured=ffprobe_configured,
            resolved=resolve_tool_path(ffprobe_configured),
        ),
    )


def discover_video_tools(*, include_package_search: bool = True) -> VideoToolHealth:
    """Search common Windows install locations for an existing FFmpeg pair.

    The configured defaults are checked first through ``shutil.which`` so a
    working PATH install wins. The search is bounded to known locations and
    never walks an entire drive.
    """
    found: dict[str, str | None] = {"ffmpeg": None, "ffprobe": None}

    for kind in ("ffmpeg", "ffprobe"):
        found[kind] = _which_tool(kind)

    if not all(found.values()):
        directories = _candidate_directories()
        names = _candidate_file_names()
        for kind in ("ffmpeg", "ffprobe"):
            if found[kind]:
                continue
            for directory in directories:
                candidate = _first_existing(directory, names[kind])
                if candidate:
                    found[kind] = str(candidate)
                    break
        # Most distributions keep both binaries in the same bin folder.
        for kind, sibling in (("ffmpeg", "ffprobe"), ("ffprobe", "ffmpeg")):
            raw = found[kind]
            if raw and not found[sibling]:
                other = _sibling_tool(raw, sibling)
                if other:
                    found[sibling] = str(other)
    if include_package_search and not all(found.values()):
        package_dirs = _winget_package_tool_dirs()
        for kind in ("ffmpeg", "ffprobe"):
            if found[kind]:
                continue
            for candidate in package_dirs.get(kind, ()):
                found[kind] = str(candidate)
                break
        for kind, sibling in (("ffmpeg", "ffprobe"), ("ffprobe", "ffmpeg")):
            raw = found[kind]
            if raw and not found[sibling]:
                other = _sibling_tool(raw, sibling)
                if other:
                    found[sibling] = str(other)

    return VideoToolHealth(
        ffmpeg=ToolStatus("ffmpeg", "ffmpeg", found["ffmpeg"]),
        ffprobe=ToolStatus("ffprobe", "ffprobe", found["ffprobe"]),
    )


def tool_version(path: str, kind: str, timeout_seconds: float = 5.0) -> str | None:
    """Return the first version line reported by a tool, or None on failure."""
    try:
        if not Path(path).is_file():
            return None
        completed = subprocess.run(
            [path, "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    output = f"{completed.stdout}\n{completed.stderr}".strip()
    if f"{kind} version" not in output.lower():
        return None
    for line in output.splitlines():
        if line.strip():
            return line.strip()
    return None


def validate_tool(path: str, kind: str, timeout_seconds: float = 5.0) -> bool:
    """Run ``<tool> -version`` and make sure it reports the expected tool."""
    return tool_version(path, kind, timeout_seconds) is not None


def winget_executable() -> str | None:
    """Locate the winget command, including its per-user WindowsApps alias."""
    for name in ("winget", "winget.exe"):
        found = shutil.which(name)
        if found:
            return found
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        alias = Path(local_app_data) / "Microsoft" / "WindowsApps" / "winget.exe"
        if alias.is_file():
            return str(alias)
    return None


def winget_install_args() -> list[str]:
    """Arguments used for a non-interactive FFmpeg install through winget."""
    return list(_WINGET_ARGS)


def find_tool_in_folder(folder: Path, kind: str) -> str | None:
    """Return the path to a tool binary directly inside ``folder``."""
    try:
        if not folder.is_dir():
            return None
    except OSError:
        return None
    for name in _candidate_file_names()[kind]:
        candidate = folder / name
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return None


def install_ffmpeg_with_winget(
    timeout_seconds: float = 600.0,
    cancel_event: threading.Event | None = None,
) -> tuple[bool, str]:
    """Run the winget install and return (success, captured output)."""
    winget = winget_executable()
    if winget is None:
        return False, "winget is not available on this computer."
    try:
        process = subprocess.Popen(
            [winget, *winget_install_args()],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Could not run winget: {exc}"
    deadline = time.monotonic() + timeout_seconds
    stdout_parts: list[str] = []
    stderr_parts: list[str] = []
    readers: list[threading.Thread] = []
    stdout = getattr(process, "stdout", None)
    stderr = getattr(process, "stderr", None)
    can_drain = (
        stdout is not None
        and stderr is not None
        and hasattr(stdout, "read")
        and hasattr(stderr, "read")
    )

    def _read_stream(stream: object, sink: list[str]) -> None:
        try:
            sink.append(stream.read())  # type: ignore[attr-defined]
        except (OSError, ValueError):
            sink.append("")

    if can_drain:
        for stream, sink in ((stdout, stdout_parts), (stderr, stderr_parts)):
            reader = threading.Thread(target=_read_stream, args=(stream, sink), daemon=True)
            reader.start()
            readers.append(reader)

    def _finish_readers() -> None:
        for reader in readers:
            reader.join(timeout=5.0)

    while process.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            process.terminate()
            try:
                process.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            _finish_readers()
            return False, "Installation cancelled."
        if time.monotonic() >= deadline:
            process.kill()
            process.wait()
            _finish_readers()
            return False, "winget timed out while installing FFmpeg."
        time.sleep(0.1)
    if can_drain:
        _finish_readers()
        stdout_text = "".join(stdout_parts)
        stderr_text = "".join(stderr_parts)
    else:
        stdout_text, stderr_text = process.communicate()
    output = "\n".join(part.strip() for part in (stdout_text, stderr_text) if part and part.strip())
    if process.returncode != 0:
        return False, output or f"winget exited with code {process.returncode}."
    return True, output


def _which_tool(kind: str) -> str | None:
    for name in (kind, f"{kind}.exe"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _candidate_file_names() -> dict[str, tuple[str, ...]]:
    names: dict[str, tuple[str, ...]] = {}
    for kind in ("ffmpeg", "ffprobe"):
        if os.name == "nt":
            names[kind] = (f"{kind}.exe", kind)
        else:
            names[kind] = (kind, f"{kind}.exe")
    return names


def _candidate_directories() -> list[Path]:
    directories: list[Path] = []
    seen: set[str] = set()

    def add(raw: str | os.PathLike[str] | None) -> None:
        if not raw:
            return
        path = Path(os.path.expandvars(str(raw))).expanduser()
        key = os.path.normcase(str(path))
        if key not in seen:
            seen.add(key)
            directories.append(path)

    for entry in _path_entries():
        add(entry)
    local_app_data = os.environ.get("LOCALAPPDATA")
    program_files = os.environ.get("PROGRAMFILES")
    program_files_x86 = os.environ.get("PROGRAMFILES(X86)")
    user_profile = os.environ.get("USERPROFILE")
    if local_app_data:
        add(Path(local_app_data) / "Microsoft" / "WinGet" / "Links")
        add(Path(local_app_data) / "Programs" / "ffmpeg" / "bin")
    if program_files:
        add(Path(program_files) / "ffmpeg" / "bin")
    if program_files_x86:
        add(Path(program_files_x86) / "ffmpeg" / "bin")
    if user_profile:
        add(Path(user_profile) / "scoop" / "shims")
    add(os.environ.get("CHOCOLATEYINSTALL", r"C:\ProgramData\chocolatey") + "\\bin")
    add(r"C:\ffmpeg\bin")
    return directories


def _path_entries() -> list[str]:
    entries = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    if os.name != "nt":
        return entries
    seen = {os.path.normcase(p) for p in entries}
    for raw in _registry_path_values():
        for part in raw.split(os.pathsep):
            if part and os.path.normcase(part) not in seen:
                seen.add(os.path.normcase(part))
                entries.append(part)
    return entries


def _registry_path_values() -> list[str]:
    try:
        import winreg
    except ImportError:
        return []
    values: list[str] = []
    locations = [
        (winreg.HKEY_CURRENT_USER, r"Environment", "Path"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
            "Path",
        ),
    ]
    for root, key_name, value_name in locations:
        try:
            with winreg.OpenKey(root, key_name) as key:
                value, _kind = winreg.QueryValueEx(key, value_name)
        except OSError:
            continue
        if isinstance(value, str):
            values.append(value)
    return values


def _first_existing(directory: Path, names: tuple[str, ...]) -> Path | None:
    for name in names:
        candidate = directory / name
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def _sibling_tool(path: str, kind: str) -> Path | None:
    folder = Path(path).parent
    for name in _candidate_file_names()[kind]:
        sibling = folder / name
        try:
            if sibling.is_file():
                return sibling
        except OSError:
            continue
    return None


def _winget_package_tool_dirs() -> dict[str, list[Path]]:
    results: dict[str, list[Path]] = {"ffmpeg": [], "ffprobe": []}
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return results
    packages = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
    if not packages.is_dir():
        return results
    try:
        package_roots = [
            entry
            for entry in packages.iterdir()
            if entry.is_dir() and entry.name.lower().startswith("gyan.ffmpeg")
        ]
    except OSError:
        return results
    for package_root in package_roots:
        for kind in ("ffmpeg", "ffprobe"):
            if results[kind]:
                continue
            try:
                for candidate in package_root.rglob(_candidate_file_names()[kind][0]):
                    if candidate.is_file():
                        results[kind].append(candidate)
                        break
            except OSError:
                continue
    return results


def is_bundled_temp_path(path: str) -> bool:
    """True when a path points into PyInstaller's temporary extraction dir."""
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return False
    try:
        return Path(path).resolve(strict=False).is_relative_to(Path(meipass).resolve(strict=False))
    except OSError:
        return False
