"""Configuration invariants added by the codebase audit."""

from dataclasses import replace

import pytest

from akin_video_finder.configuration.models import Config, RootConfig


class TestRootOverlap:
    def test_drive_root_and_child_overlap(self) -> None:
        with pytest.raises(ValueError, match="must not overlap"):
            Config(roots=[RootConfig(path="C:\\"), RootConfig(path="C:\\Users")])

    def test_case_and_dotdot_spellings_overlap(self) -> None:
        with pytest.raises(ValueError, match="must not overlap"):
            Config(
                roots=[
                    RootConfig(path="C:\\Users"),
                    RootConfig(path="c:/users/sub/.."),
                ]
            )


class TestMatchingGrid:
    def test_frame_size_must_be_divisible_by_four(self) -> None:
        cfg = Config(roots=[RootConfig(path="/library")])
        with pytest.raises(ValueError, match="divisible by 4"):
            replace(
                cfg,
                matching=replace(cfg.matching, frame_width=18, frame_height=18),
            )
