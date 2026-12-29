"""Windows-specific platform utilities."""

import contextlib
import os
from pathlib import Path
from typing import Any, Final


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

# SHFileOperationW opcodes/flags (kept for callers/tests that inspect them)
FO_DELETE: Final = 0x3
FOF_ALLOWUNDO: Final = 0x40
FOF_NOCONFIRMATION: Final = 0x10
FOF_SILENT: Final = 0x4
FOF_NOERRORUI: Final = 0x400
FOF_WANTNUKEWARNING: Final = 0x4000

# IFileOperation flags (shobjidl_core.h). FOFX_RECYCLEONDELETE makes the
# operation fail instead of permanently deleting when the item cannot be
# recycled, which is what keeps this path safe.
FOFX_RECYCLEONDELETE: Final = 0x00080000
RECYCLE_OPERATION_FLAGS: Final = (
    FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOFX_RECYCLEONDELETE
)

# COM constants
_CLSCTX_ALL: Final = 23
_COINIT_APARTMENTTHREADED: Final = 0x2
_RPC_E_CHANGED_MODE: Final = -2147417850  # 0x80010106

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
        answer = ctypes.windll.shell32.SHAppBarMessage(ABM_GETTASKBARPOS, ctypes.byref(data))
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


def _guid(text: str) -> Any:
    """Build a ctypes GUID from a braced GUID string."""
    import ctypes

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_ulong),
            ("Data2", ctypes.c_ushort),
            ("Data3", ctypes.c_ushort),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    parts = text.strip("{}").split("-")
    data4 = bytes.fromhex(parts[3] + parts[4])
    return GUID(
        int(parts[0], 16),
        int(parts[1], 16),
        int(parts[2], 16),
        (ctypes.c_ubyte * 8)(*data4),
    )


def _com_call(pointer: Any, index: int, *types: Any) -> Any:
    """Return a callable for one COM vtable slot."""
    import ctypes

    vtable = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    prototype = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)
    return prototype(vtable[index])


def send_to_recycle_bin(path: Path) -> bool:
    """Send a file to the Windows Recycle Bin through IFileOperation.

    The recycle-only flag makes Windows fail the operation when the item
    cannot be recycled instead of silently deleting it permanently. The
    caller quarantines the file on any False result.

    Args:
        path: The file to recycle.

    Returns:
        True only when the shell confirmed a non-aborted recycle and the
        source path is gone. False on non-Windows, a shell error, refusal,
        or user abort.
    """
    import sys

    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoCreateInstance.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long
    shell32.SHCreateItemFromParsingName.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    shell32.SHCreateItemFromParsingName.restype = ctypes.c_long

    initialized = False
    shell_item = ctypes.c_void_p()
    operation = ctypes.c_void_p()
    try:
        hr = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
        if hr >= 0:
            initialized = True
        elif hr != _RPC_E_CHANGED_MODE:
            return False

        clsid = _guid("{3AD05575-8857-4850-9277-11B85BDB8E09}")
        iid_operation = _guid("{947AAB5F-0A5C-4C13-B4D6-4BF7836FC9F8}")
        hr = ole32.CoCreateInstance(
            ctypes.byref(clsid),
            None,
            _CLSCTX_ALL,
            ctypes.byref(iid_operation),
            ctypes.byref(operation),
        )
        if hr < 0 or not operation.value:
            return False

        iid_shell_item = _guid("{43826D1E-E718-42EE-BC55-A1E261C37BFE}")
        hr = shell32.SHCreateItemFromParsingName(
            str(path),
            None,
            ctypes.byref(iid_shell_item),
            ctypes.byref(shell_item),
        )
        if hr < 0 or not shell_item.value:
            return False

        set_flags = _com_call(operation, 5, wintypes.DWORD)
        if set_flags(operation, RECYCLE_OPERATION_FLAGS) < 0:
            return False

        delete_item = _com_call(operation, 18, ctypes.c_void_p, ctypes.c_void_p)
        if delete_item(operation, shell_item, None) < 0:
            return False

        perform = _com_call(operation, 21)
        if perform(operation) < 0:
            return False

        aborted = wintypes.BOOL(False)
        get_aborted = _com_call(operation, 22, ctypes.POINTER(wintypes.BOOL))
        if get_aborted(operation, ctypes.byref(aborted)) < 0 or aborted.value:
            return False
        return not path.exists()
    except (AttributeError, OSError):
        return False
    finally:
        for pointer in (shell_item, operation):
            if pointer.value:
                with contextlib.suppress(Exception):
                    _com_call(pointer, 2)(pointer)
        if initialized:
            ole32.CoUninitialize()
