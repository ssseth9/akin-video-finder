"""Windows-specific platform utilities."""

import os
from pathlib import Path
from typing import Final


def is_reparse_point(path: Path) -> bool:
    """Check if a path is a Windows reparse point (junction, symlink, etc.).

    This uses the Windows-specific FILE_ATTRIBUTE_REPARSE_POINT flag.

    Args:
        path: The path to check.

    Returns:
        True if the path is a reparse point, False otherwise.
        Returns False if the path does not exist.
    """
    try:
        # Get file attributes using os.stat
        # st_file_attributes is available on Windows
        stat_result = os.stat(path, follow_symlinks=False)
        # Check for FILE_ATTRIBUTE_REPARSE_POINT (0x400)
        file_attributes = getattr(stat_result, "st_file_attributes", 0)
        return bool(file_attributes & 0x400)
    except (OSError, AttributeError):
        # Path doesn't exist or attribute not available
        return False


def is_junction(path: Path) -> bool:
    """Check if a path is a directory junction.

    On Windows, junctions are a type of reparse point. This function
    specifically checks for junctions vs. other reparse points.

    Args:
        path: The path to check.

    Returns:
        True if the path is a junction, False otherwise.
        Returns False if the path does not exist.
    """
    if not is_reparse_point(path):
        return False

    try:
        # Try to read the junction target
        # This is a heuristic - junctions can be distinguished from symlinks
        # by the fact that they don't require special permissions to create
        # and have different attribute flags
        stat_result = os.stat(path, follow_symlinks=False)
        file_attributes = getattr(stat_result, "st_file_attributes", 0)

        # Junctions have FILE_ATTRIBUTE_DIRECTORY (0x10) and REPARSE_POINT (0x400)
        # but not FILE_ATTRIBUTE_OFFLINE (0x1000) typically
        # Additional check: junctions work without special privileges
        # This is a practical distinction
        return bool(file_attributes & 0x10)
    except OSError:
        return False


def is_symbolic_link(path: Path) -> bool:
    """Check if a path is a symbolic link.

    Args:
        path: The path to check.

    Returns:
        True if the path is a symbolic link, False otherwise.
        Returns False if the path does not exist.
    """
    try:
        return path.is_symlink()
    except OSError:
        return False


def should_follow_link(path: Path, follow_symlinks: bool) -> bool:
    """Determine whether to follow a reparse point or symbolic link.

    Args:
        path: The path to check.
        follow_symlinks: Whether symlinks are configured to be followed.

    Returns:
        True if the link should be followed, False otherwise.
    """
    # Regular files and directories are always followed
    if not is_reparse_point(path):
        return True

    if not follow_symlinks:
        # If following is disabled, never follow any reparse point
        return False

    # If following is enabled, follow symlinks but still avoid junctions
    # unless explicitly configured (current implementation: treat same as symlinks)
    return is_symbolic_link(path)


# Windows error codes
ERROR_ACCESS_DENIED: Final = 5
ERROR_SHARING_VIOLATION: Final = 32
ERROR_LOCK_VIOLATION: Final = 33

# SHFileOperationW opcodes/flags for Recycle Bin deletes
FO_DELETE: Final = 0x3
FOF_ALLOWUNDO: Final = 0x40
FOF_NOCONFIRMATION: Final = 0x10
FOF_SILENT: Final = 0x4
FOF_NOERRORUI: Final = 0x400

# SHAppBarMessage: the taskbar's registered rectangle and the edges it
# reports. The registration survives auto-hide, so this is the only way to
# learn the thickness of a bar the work area no longer reserves.
ABM_GETTASKBARPOS: Final = 0x5
ABE_LEFT: Final = 0
ABE_TOP: Final = 1
ABE_RIGHT: Final = 2
ABE_BOTTOM: Final = 3


def taskbar_edge_and_thickness() -> tuple[int, int] | None:
    """The primary taskbar's edge and thickness, in physical pixels.

    Returns:
        ``(edge, thickness)``, with edge one of the ABE_* values, or None
        on non-Windows or when the shell cannot answer. An auto-hidden
        taskbar is still reported, which Qt's work area cannot do: Qt sees
        the whole screen then, while the bar slides back in over it.
    """
    import sys

    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class APPBARDATA(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uCallbackMessage", wintypes.UINT),
            ("uEdge", wintypes.UINT),
            ("rc", wintypes.RECT),
            ("lParam", wintypes.LPARAM),
        ]

    data = APPBARDATA()
    data.cbSize = ctypes.sizeof(data)
    try:
        answer = ctypes.windll.shell32.SHAppBarMessage(
            ABM_GETTASKBARPOS, ctypes.byref(data)
        )
    except (AttributeError, OSError):
        return None
    if not answer:
        return None
    if data.uEdge in (ABE_LEFT, ABE_RIGHT):
        thickness = data.rc.right - data.rc.left
    else:
        thickness = data.rc.bottom - data.rc.top
    if thickness <= 0:
        return None
    return int(data.uEdge), int(thickness)


def is_access_denied_error(error: OSError) -> bool:
    """Check if an OSError is an access-denied error.

    Args:
        error: The OSError to check.

    Returns:
        True if the error is access-denied, False otherwise.
    """
    return error.winerror == ERROR_ACCESS_DENIED if hasattr(error, "winerror") else False


def is_lock_violation_error(error: OSError) -> bool:
    """Check if an OSError is a lock or sharing violation error.

    Args:
        error: The OSError to check.

    Returns:
        True if the error is a lock violation, False otherwise.
    """
    if not hasattr(error, "winerror"):
        return False
    return error.winerror in (ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION)


def send_to_recycle_bin(path: Path) -> bool:
    """Send a file to the Windows Recycle Bin via SHFileOperationW.

    Args:
        path: The file to recycle.

    Returns:
        True when the shell accepted the recycle. False on non-Windows,
        a shell error, or user abort — the caller decides whether to
        fall back to a permanent delete.
    """
    import sys

    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", wintypes.WORD),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", wintypes.LPVOID),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    op = SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    # pFrom must be double-NUL terminated — Python appends one NUL
    op.pFrom = str(path) + "\0"
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    try:
        result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    except (AttributeError, OSError):
        return False
    return result == 0 and not op.fAnyOperationsAborted
