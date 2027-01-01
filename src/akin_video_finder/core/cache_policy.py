"""Cache invalidation policy for video metadata."""

PROBE_ALGORITHM_VERSION = "1.0"


class CachePolicy:
    """Policy for determining when cached metadata can be reused."""

    def __init__(self, algorithm_version: str = PROBE_ALGORITHM_VERSION) -> None:
        """Initialize the cache policy.

        Args:
            algorithm_version: Current probe algorithm version.
        """
        self.algorithm_version = algorithm_version

    def should_reprobe(
        self,
        current_size: int,
        current_mtime_ns: int,
        cached_file: dict,
        cached_probe: dict | None,
    ) -> bool:
        """Determine if a file should be re-probed.

        Args:
            current_size: Current file size.
            current_mtime_ns: Current file modification time.
            cached_file: Cached file record from database.
            cached_probe: Cached probe metadata from database (may be None).

        Returns:
            True if file should be re-probed, False if cache can be reused.
        """
        # If no cached probe exists, must probe
        if cached_probe is None:
            return True

        # A missing executable or a timeout says nothing lasting about the
        # file. Re-probe these transient failures on every scan instead of
        # trusting them until the file changes.
        if cached_probe.get("status") == "failed" and cached_probe.get("error_category") in {
            "executable_not_found",
            "timeout",
            "os_error",
        }:
            return True

        # Check algorithm version
        cached_algorithm_version = cached_probe.get("algorithm_version")
        if cached_algorithm_version != self.algorithm_version:
            return True

        # Check size
        cached_size = cached_file.get("size")
        if cached_size != current_size:
            return True

        # Check mtime
        cached_mtime = cached_file.get("mtime_ns")
        return cached_mtime != current_mtime_ns
