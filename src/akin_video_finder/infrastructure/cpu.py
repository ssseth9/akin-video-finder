"""Choose a scan worker count that leaves the machine usable.

The scan's FFmpeg children are CPU-heavy. A fixed pool sized from the core
count alone saturates a small machine and makes every other app stutter. The
count is therefore capped by the CPU that is actually idle at the start of a
scan, and never above a conservative share of the machine.
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from ctypes import wintypes

_SAMPLE_SECONDS = 0.1
_SAMPLE_MAX_AGE = 10.0
_sample_cache: tuple[float, float] | None = None


class _FileTime(ctypes.Structure):
    _fields_ = [
        ("low", wintypes.DWORD),
        ("high", wintypes.DWORD),
    ]

    def value(self) -> int:
        return (int(self.high) << 32) | int(self.low)


def _system_times() -> tuple[int, int, int] | None:
    if sys.platform != "win32":
        return None
    idle = _FileTime()
    kernel = _FileTime()
    user = _FileTime()
    ok = ctypes.windll.kernel32.GetSystemTimes(
        ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
    )
    if not ok:
        return None
    return idle.value(), kernel.value(), user.value()


def free_cpu_fraction(sample_seconds: float = _SAMPLE_SECONDS) -> float:
    """Fraction of CPU time that was idle over a short sample.

    Returns 1.0 when the platform cannot report it, which makes the caller
    fall back to the conservative core-share cap rather than to an unbounded
    pool.
    """
    global _sample_cache
    now = time.monotonic()
    if _sample_cache is not None:
        sampled_at, value = _sample_cache
        if now - sampled_at <= _SAMPLE_MAX_AGE:
            return value
    first = _system_times()
    if first is None:
        return 1.0
    time.sleep(max(0.02, sample_seconds))
    second = _system_times()
    if second is None:
        return 1.0
    idle_delta = second[0] - first[0]
    total_delta = (second[1] - first[1]) + (second[2] - first[2])
    if total_delta <= 0:
        return 1.0
    value = max(0.0, min(1.0, idle_delta / total_delta))
    _sample_cache = (time.monotonic(), value)
    return value


def resolve_worker_count(configured: int) -> int:
    """Cap a configured worker count by idle CPU and a core-count share.

    The hard share is deliberately low: two workers on a four-core machine,
    two on eight, and four on sixteen. A mostly busy machine gets one. The
    configured value is never exceeded, so a user who wants a smaller pool
    still gets it.
    """
    cores = max(1, os.cpu_count() or 1)
    configured = max(1, int(configured))
    idle = free_cpu_fraction()
    by_idle = max(1, int(cores * idle * 0.6))
    by_share = max(2, cores // 4)
    return max(1, min(configured, by_idle, by_share))
