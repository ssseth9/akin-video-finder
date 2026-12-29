"""Band-hit counting and candidate-pair generation invariants."""

from akin_video_finder.application.perceptual_match import pairs_with_min_hits


class TestPairsWithMinHits:
    def test_one_shared_bucket_matches_with_min_hits_one(self) -> None:
        index = {(0, 1): {1, 2}}
        assert pairs_with_min_hits(index, cap=100, min_hits=1) == {(1, 2): 1}

    def test_one_shared_bucket_does_not_match_with_min_hits_two(self) -> None:
        index = {(0, 1): {1, 2}}
        assert pairs_with_min_hits(index, cap=100, min_hits=2) == {}

    def test_two_shared_buckets_count_twice(self) -> None:
        index = {(0, 1): {1, 2}, (1, 1): {1, 2, 3}}
        hits = pairs_with_min_hits(index, cap=100, min_hits=2)
        assert hits == {(1, 2): 2}

    def test_oversized_buckets_are_ignored(self) -> None:
        index = {(0, 1): {1, 2, 3, 4}}
        assert pairs_with_min_hits(index, cap=3, min_hits=1) == {}
