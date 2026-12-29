"""Cache invalidation policy for video metadata."""

from akin_video_finder.core.cache_policy import CachePolicy


def _should_reprobe(cached_probe: dict | None, *, size: int = 100, mtime_ns: int = 1000) -> bool:
    policy = CachePolicy(algorithm_version="1.0")
    return policy.should_reprobe(
        current_size=size,
        current_mtime_ns=mtime_ns,
        cached_file={"size": 100, "mtime_ns": 1000},
        cached_probe=cached_probe,
    )


def test_successful_probe_is_reused_when_identity_matches() -> None:
    cached = {
        "status": "success",
        "algorithm_version": "1.0",
    }

    assert not _should_reprobe(cached)


def test_cached_transient_failures_are_always_retried() -> None:
    for category in ("executable_not_found", "timeout", "os_error"):
        cached = {
            "status": "failed",
            "error_category": category,
            "algorithm_version": "1.0",
        }
        assert _should_reprobe(cached)


def test_other_cached_probe_failures_stay_cached() -> None:
    cached = {
        "status": "failed",
        "error_category": "execution_error",
        "algorithm_version": "1.0",
    }

    assert not _should_reprobe(cached)


def test_changed_file_or_algorithm_reprobes() -> None:
    cached = {
        "status": "success",
        "algorithm_version": "1.0",
    }

    assert _should_reprobe(cached, size=101)
    assert _should_reprobe(cached, mtime_ns=1001)
    assert _should_reprobe({**cached, "algorithm_version": "0.9"})
