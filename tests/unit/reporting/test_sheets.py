"""Failure-isolated tile batches: a slow seek costs its row, not the sheet.

Sheets used to render one input per FFmpeg process. That isolated a stalled
seek to one tile but paid thirteen process starts and a dozen PNG decodes on
every sheet. Four inputs now share a process but write four independent tile
files; when one seek stalls the other three tiles survive, and the missing
one is retried alone. The old four-input batch fed xstack directly, so one
stall lost the whole sheet — 81 such timeouts in one library's log, each
leaving the review card on "rendering…".
"""

import subprocess
from pathlib import Path

import pytest

from akin_video_finder.reporting import sheets

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + b"\x00\x00\x00\x00IEND\xaeB`\x82"


class FakeFfmpeg:
    """Stands in for ``run_ffmpeg_bounded``: records calls, writes the files."""

    def __init__(
        self,
        stall: set[float] | None = None,
        xstack_ok: bool = True,
        truncated: set[float] | None = None,
    ) -> None:
        self.calls: list[list[str]] = []
        self.timeouts: list[int] = []
        self.stall = stall or set()
        self.truncated = truncated or set()
        self.xstack_ok = xstack_ok

    def __call__(self, args: list[str], timeout_seconds: int) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(list(args))
        self.timeouts.append(timeout_seconds)
        if "xstack=inputs" in " ".join(args):
            if self.xstack_ok:
                Path(args[-1]).write_bytes(b"jpeg")
            return subprocess.CompletedProcess(args, 0 if self.xstack_ok else 1, b"", b"boom")

        positions = [float(args[index + 1]) for index, arg in enumerate(args) if arg == "-ss"]
        outputs = [Path(arg) for arg in args if arg.endswith(".png")]
        stalled = False
        for position, output in zip(positions, outputs, strict=True):
            if round(position, 3) in self.stall:
                stalled = True
                continue
            if round(position, 3) in self.truncated:
                output.write_bytes(PNG[:12])
            else:
                output.write_bytes(PNG)
        if stalled:
            raise subprocess.TimeoutExpired(args, timeout_seconds)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    def tile_calls(self) -> list[list[str]]:
        return [c for c in self.calls if "xstack=inputs" not in " ".join(c)]

    def batch_calls(self) -> list[list[str]]:
        return [c for c in self.tile_calls() if sum(1 for arg in c if arg == "-i") > 1]

    def timestamps(self) -> list[float]:
        return [
            float(call[index + 1])
            for call in self.tile_calls()
            for index, arg in enumerate(call)
            if arg == "-ss"
        ]


@pytest.fixture()
def fake(monkeypatch):
    recorder = FakeFfmpeg()

    def _install(**kwargs):
        recorder.__init__(**kwargs)
        monkeypatch.setattr(sheets, "run_ffmpeg_bounded", recorder)
        monkeypatch.setattr(sheets, "ffmpeg_pathological", lambda _path: False)
        return recorder

    return _install


def _render(tmp_path: Path, seconds: float = 600.0) -> bool:
    return sheets.generate_contact_sheet(
        tmp_path / "video.mp4",
        seconds,
        tmp_path / "sheet.jpg",
        timeout_seconds=60,
    )


def test_tiles_are_extracted_in_four_input_batches(tmp_path, fake):
    ffmpeg = fake()
    assert _render(tmp_path)

    tiles = sheets.SHEET_COLUMNS * sheets.SHEET_ROWS
    batches = ffmpeg.batch_calls()
    assert len(batches) == tiles // sheets.SHEET_TILE_BATCH
    for call in batches:
        assert call.count("-i") == sheets.SHEET_TILE_BATCH
        assert call.count("-ss") == sheets.SHEET_TILE_BATCH
        assert sum(1 for arg in call if arg.endswith(".png")) == sheets.SHEET_TILE_BATCH
    assert len(ffmpeg.tile_calls()) < tiles


def test_every_tile_uses_the_exact_timestamp(tmp_path, fake):
    """Preview tiles must match the full-size overlay, not a nearby keyframe.

    Keyframe snapping was faster, but two copies with different GOPs then
    showed different moments for the same sample, and a clicked tile opened
    a different frame than the tile displayed.
    """
    ffmpeg = fake()
    assert _render(tmp_path)

    for call in ffmpeg.tile_calls():
        assert "-skip_frame" not in call


def test_the_batch_maps_the_video_and_not_the_cover_art(tmp_path, fake):
    """The uppercase stream specifier keeps embedded cover art out.

    `0:v` selects every video stream. A file with cover art has two, and
    asking the image muxer for two outputs at one path wrote neither while
    ffmpeg exited 0 — "Output file is empty, nothing was encoded".
    """
    ffmpeg = fake()
    assert _render(tmp_path)

    for call in ffmpeg.batch_calls():
        graph = call[call.index("-filter_complex") + 1]
        for slot in range(sheets.SHEET_TILE_BATCH):
            assert f"[{slot}:V:0]scale=" in graph

    # A hole retried alone uses the plain map form
    retries = [c for c in ffmpeg.tile_calls() if sum(1 for arg in c if arg == "-i") == 1]
    for call in retries:
        assert call[call.index("-map") + 1] == "0:V:0"


def test_one_stalled_tile_still_produces_the_sheet(tmp_path, fake):
    ffmpeg = fake()
    position = sheets.signature_timestamps(600.0, sheets.SHEET_COLUMNS * sheets.SHEET_ROWS - 4)[2]
    ffmpeg.stall = {round(position, 3)}

    assert _render(tmp_path)
    assert (tmp_path / "sheet.jpg").exists()
    # The hole was filled from a sibling, so all twelve inputs still stack
    xstack = next(c for c in ffmpeg.calls if "xstack=inputs" in " ".join(c))
    assert xstack.count("-i") == sheets.SHEET_COLUMNS * sheets.SHEET_ROWS
    # The stalled sample was retried in its own process, not left to the fill
    retries = [c for c in ffmpeg.tile_calls() if sum(1 for arg in c if arg == "-i") == 1]
    assert len(retries) == 1
    assert float(retries[0][retries[0].index("-ss") + 1]) == round(position, 3)


def test_a_truncated_tile_is_retried_before_the_fill(tmp_path, fake):
    ffmpeg = fake()
    position = sheets.signature_timestamps(600.0, sheets.SHEET_COLUMNS * sheets.SHEET_ROWS - 4)[3]
    ffmpeg.truncated = {round(position, 3)}

    assert _render(tmp_path)
    retries = [c for c in ffmpeg.tile_calls() if sum(1 for arg in c if arg == "-i") == 1]
    assert len(retries) == 1
    assert float(retries[0][retries[0].index("-ss") + 1]) == round(position, 3)


def test_memory_heavy_files_keep_single_input_extraction(tmp_path, fake, monkeypatch):
    ffmpeg = fake()
    monkeypatch.setattr(sheets, "ffmpeg_pathological", lambda _path: True)

    assert _render(tmp_path)
    assert not ffmpeg.batch_calls()
    assert len(ffmpeg.tile_calls()) == sheets.SHEET_COLUMNS * sheets.SHEET_ROWS


def test_a_batch_that_marks_the_file_slow_falls_back_within_the_sheet(tmp_path, fake, monkeypatch):
    ffmpeg = fake()
    state = {"heavy": False}
    monkeypatch.setattr(sheets, "ffmpeg_pathological", lambda _path: state["heavy"])

    def record(args, timeout_seconds):
        result = ffmpeg(args, timeout_seconds)
        if "xstack=inputs" not in " ".join(args) and args.count("-i") > 1:
            state["heavy"] = True
        return result

    monkeypatch.setattr(sheets, "run_ffmpeg_bounded", record)
    assert _render(tmp_path)

    calls = ffmpeg.tile_calls()
    assert calls[0].count("-i") == sheets.SHEET_TILE_BATCH
    assert all(call.count("-i") == 1 for call in calls[1:])


def test_every_tile_stalling_is_a_failure(tmp_path, fake):
    positions = sheets.signature_timestamps(600.0, sheets.SHEET_COLUMNS * sheets.SHEET_ROWS - 4)
    fake(stall={round(p, 3) for p in positions} | {0.0})

    assert not _render(tmp_path)
    assert not (tmp_path / "sheet.jpg").exists()


def test_no_batch_may_spend_the_whole_budget(tmp_path, fake):
    ffmpeg = fake()
    assert _render(tmp_path)

    # A stalled row may not starve the rows after it or the retries
    tile_timeouts = [
        timeout
        for call, timeout in zip(ffmpeg.calls, ffmpeg.timeouts, strict=True)
        if "xstack=inputs" not in " ".join(call)
    ]
    assert tile_timeouts
    assert max(tile_timeouts) <= 30


def test_a_spent_budget_stops_the_tiles(tmp_path, fake, monkeypatch):
    ffmpeg = fake()
    clock = [0.0]

    def _now() -> float:
        clock[0] += 35.0  # every call burns thirty-five seconds
        return clock[0]

    monkeypatch.setattr(sheets.time, "monotonic", _now)
    # Four tiles arrived before the allowance ran out: the sheet is built
    # from those, with the holes filled from a sibling. A partial sheet beats
    # no sheet — but the remaining batches must not be attempted
    assert _render(tmp_path)
    assert (tmp_path / "sheet.jpg").exists()
    assert len(ffmpeg.tile_calls()) < sheets.SHEET_COLUMNS * sheets.SHEET_ROWS


def test_a_failed_compose_is_a_failure(tmp_path, fake):
    fake(xstack_ok=False)
    assert not _render(tmp_path)
    assert not (tmp_path / "sheet.jpg").exists()


def test_contact_sheet_timestamps_are_one_per_tile():
    timestamps = sheets.contact_sheet_timestamps(600.0)
    assert len(timestamps) == sheets.SHEET_COLUMNS * sheets.SHEET_ROWS
    assert timestamps == sorted(timestamps)
    assert timestamps[0] >= 0.0
    assert timestamps[-1] <= 600.0


def test_contact_sheet_timestamps_handle_unknown_duration():
    timestamps = sheets.contact_sheet_timestamps(0.0)
    assert len(timestamps) == sheets.SHEET_COLUMNS * sheets.SHEET_ROWS
    assert set(timestamps) == {0.0}


def test_the_sheet_renderer_uses_the_same_timestamps(fake, tmp_path):
    ffmpeg = fake()
    sheets.generate_contact_sheet(
        tmp_path / "video.mp4",
        600.0,
        tmp_path / "sheet.jpg",
        ffmpeg_path="ffmpeg",
    )
    expected = sheets.contact_sheet_timestamps(600.0)
    assert ffmpeg.timestamps() == expected


def test_short_clip_renders_in_one_sequential_pass(tmp_path, fake):
    ffmpeg = fake()
    assert _render(tmp_path, seconds=10.0)

    assert len(ffmpeg.calls) == 1
    call = ffmpeg.calls[0]
    assert call.count("-i") == 1
    assert "-ss" not in call
    graph = call[call.index("-filter_complex") + 1]
    assert "select=gte(t" in graph
    assert "xstack=inputs=12" in graph


def test_short_clip_falls_back_when_sequential_pass_fails(tmp_path, fake, monkeypatch):
    ffmpeg = fake()

    def failing_first(args, timeout_seconds):
        if "xstack=inputs=12" in " ".join(args) and "select=gte" in " ".join(args):
            ffmpeg.calls.append(list(args))
            ffmpeg.timeouts.append(timeout_seconds)
            return subprocess.CompletedProcess(args, 1, b"", b"failed")
        return ffmpeg(args, timeout_seconds)

    monkeypatch.setattr(sheets, "run_ffmpeg_bounded", failing_first)
    assert _render(tmp_path, seconds=10.0)
    assert any("select=gte" in " ".join(call) for call in ffmpeg.calls)
    assert any(call.count("-ss") > 0 for call in ffmpeg.calls)
