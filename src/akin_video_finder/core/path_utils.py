"""Windows path normalization and comparison utilities."""

import contextlib
import ntpath
import re
from pathlib import Path
from typing import Final

# Normalized path key separator - always backslash on Windows
_PATH_SEPARATOR: Final = "\\"


def normalize_path_key(path: str | Path) -> str:
    """Normalize a path for comparison using Windows semantics.

    This function:
    - Normalizes separators to backslashes
    - Removes redundant separators
    - Removes trailing separators (except for drive roots)
    - Normalizes directory components (., ..)
    - Lowercases the path for case-insensitive comparison
    - Handles UNC paths and extended-length prefixes
    - Does NOT require the path to exist
    - Does NOT resolve links on the filesystem

    The original path casing is NOT modified; this returns a comparison key only.

    Args:
        path: The path to normalize (string or Path object).

    Returns:
        A normalized comparison key string.

    Examples:
        >>> normalize_path_key("D:\\Videos\\File.mp4")
        'd:\\\\videos\\\\file.mp4'
        >>> normalize_path_key("d:/videos/file.mp4")
        'd:\\\\videos\\\\file.mp4'
        >>> normalize_path_key("D:\\\\Videos\\\\Subdir\\\\..\\\\File.mp4")
        'd:\\\\videos\\\\file.mp4'
    """
    path_str = str(path)

    # Handle empty path
    if not path_str:
        return ""

    # Normalize slashes to backslashes before lexical normalization
    normalized = path_str.replace("/", "\\")

    # ntpath keeps the special extended-length prefixes, but handle them
    # explicitly so the prefix is never normalised away.
    prefix = ""
    for candidate in ("\\\\?\\", "\\\\.\\"):
        if normalized.startswith(candidate):
            prefix = candidate
            normalized = normalized[len(candidate) :]
            break

    normalized = ntpath.normpath(normalized)
    if normalized == "." and not prefix:
        return ""
    normalized = prefix + normalized

    # ntpath.normpath removes trailing separators except on roots.
    # Lowercase for case-insensitive comparison.
    return normalized.lower()


def lexical_path_key(path: str | Path) -> str:
    """Return a normalized absolute key without resolving links."""
    raw = str(path)
    if not raw:
        return ""
    return normalize_path_key(ntpath.abspath(raw))


def paths_equivalent(path1: str | Path, path2: str | Path) -> bool:
    """Check if two paths are equivalent using Windows semantics.

    This compares normalized path keys, so it handles:
    - Case differences (D:\\Videos vs d:\videos)
    - Separator differences (/ vs \\)
    - Redundant components (., ..)
    - Trailing separators

    Args:
        path1: First path.
        path2: Second path.

    Returns:
        True if the paths are equivalent, False otherwise.
    """
    return normalize_path_key(path1) == normalize_path_key(path2)


def get_path_key(path: str | Path) -> str:
    """Get a stable comparison key for a path.

    This is an alias for normalize_path_key for clarity in domain code.

    Args:
        path: The path to get a key for.

    Returns:
        A normalized comparison key string.
    """
    return normalize_path_key(path)


def protected_path_keys(paths: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Build normalized keys for protected folders.

    Both the lexical absolute path and the link-resolved path are kept. A
    junction inside a protected folder points outside it; checking only the
    resolved path would lose the protected prefix and let a delete through.
    """
    keys: list[str] = []
    for path in paths:
        lexical = lexical_path_key(path)
        if lexical:
            keys.append(lexical)
        try:
            resolved = normalize_path_key(Path(path).resolve(strict=False))
        except OSError:
            resolved = ""
        if resolved and resolved not in keys:
            keys.append(resolved)
    return tuple(keys)


def _is_at_or_below(key: str, root: str) -> bool:
    if not root:
        return False
    if key == root:
        return True
    prefix = root if root.endswith(_PATH_SEPARATOR) else root + _PATH_SEPARATOR
    return key.startswith(prefix)


def is_protected(path: str | Path, keys: tuple[str, ...]) -> bool:
    """True when a path is a protected folder or sits below one.

    The comparison is a separator-bounded prefix, never a substring, so
    ``C:\\Videos`` does not protect ``C:\\Videos2``. Both the lexical path
    and the resolved path are checked; links must not hide protected ancestry.
    """
    candidates = [lexical_path_key(path)]
    with contextlib.suppress(OSError):
        candidates.append(normalize_path_key(Path(path).resolve(strict=False)))
    return any(_is_at_or_below(key, root) for key in candidates for root in keys)


def is_drive_root(path: str | Path) -> bool:
    r"""Check if a path is a drive root (e.g., C:\ or D:\).

    Args:
        path: The path to check.

    Returns:
        True if the path is a drive root, False otherwise.
    """
    path_str = str(path).upper()
    # Match pattern: X:\ where X is a letter
    return bool(re.match(r"^[A-Z]:\\?$", path_str))


def get_drive_letter(path: str | Path) -> str | None:
    """Extract the drive letter from a path.

    Args:
        path: The path to extract from.

    Returns:
        The drive letter (e.g., "C") or None if not a drive path.
    """
    path_str = str(path)
    match = re.match(r"^([A-Za-z]):", path_str)
    return match.group(1).upper() if match else None
