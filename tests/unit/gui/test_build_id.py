"""The window title shows the build hash in source runs and in frozen builds."""

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import subprocess  # noqa: E402
import sys  # noqa: E402

from akin_video_finder.gui import resources  # noqa: E402


def test_frozen_build_reads_hash_from_bundle(tmp_path, monkeypatch):
    (tmp_path / "resources").mkdir()
    (tmp_path / "resources" / "build-info.txt").write_text("abc1234\n", encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)

    def fail(*args, **kwargs):
        raise AssertionError("git must not run when the bundle has a build hash")

    monkeypatch.setattr(subprocess, "run", fail)
    assert resources._build_id() == "abc1234"


def test_source_checkout_falls_back_to_git(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    result = SimpleNamespace(returncode=0, stdout="e8b930a\n")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: result)
    assert resources._build_id() == "e8b930a"


def test_missing_hash_returns_empty_string(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    result = SimpleNamespace(returncode=128, stdout="")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: result)
    assert resources._build_id() == ""
