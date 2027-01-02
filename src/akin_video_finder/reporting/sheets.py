"""Contact-sheet rendering via FFmpeg for review UIs.

Each sheet is a tiled JPEG grid of frames sampled at the same positions
the matcher uses. Sheets are cached on disk keyed by file identity
(file id + mtime) so they regenerate automatically when a file changes.
"""

import logging
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from akin_video_finder.metadata.frames import (
    ffmpeg_pathological,
    run_ffmpeg_bounded,
    signature_timestamps,
)

logger = logging.getLogger(__name__)

SHEET_COLUMNS = 4
SHEET_ROWS = 3
SHEET_TILE_WIDTH = 320
# One process per row: four seeked inputs, four independent tile files. The
# old four-input batch mapped the quartet straight into xstack, so one stalled
# seek lost the whole sheet. Separate outputs keep the survivors and let the
# holes be retried one at a time.
SHEET_TILE_BATCH = SHEET_COLUMNS
# Short clips fit in one sequential decode. On a drive with slow single-queue
# random reads, twelve seeked inputs cost far more than decoding the clip once
# and selecting the same sample timestamps in order.
_SEQUENTIAL_SHEET_MAX_SECONDS = 30.0


def _render_sequential_sheet(
    file_path: Path,
    positions: list[float],
    scale_pad: str,
    columns: int,
    tile_width: int,
    tile_height: int,
    ffmpeg_path: str,
    tmp_path: Path,
    timeout_seconds: int,
) -> bool:
    """Render a whole short-clip sheet in one sequential pass, or fail."""
    tiles = len(positions)
    parts = [
        f"[0:V:0]split={tiles}" + "".join(f"[p{i}]" for i in range(tiles)),
    ]
    for index, position in enumerate(positions):
        parts.append(
            f"[p{index}]select=gte(t\\,{position:.3f}),trim=end_frame=1,{scale_pad}[t{index}]"
        )
    layout = "|".join(
        f"{(i % columns) * tile_width}_{(i // columns) * tile_height}" for i in range(tiles)
    )
    parts.append(
        "".join(f"[t{i}]" for i in range(tiles))
        + f"xstack=inputs={tiles}:layout={layout}:fill=black[out]"
    )
    args = [
        ffmpeg_path,
        "-v",
        "error",
        "-y",
        "-i",
        str(file_path),
        "-filter_complex",
        ";".join(parts),
        "-map",
        "[out]",
        "-frames:v",
        "1",
        "-max_muxing_queue_size",
        "128",
        "-an",
        "-q:v",
        "4",
        str(tmp_path),
    ]
    try:
        result = run_ffmpeg_bounded(args, int(max(5.0, timeout_seconds)))
    except (subprocess.TimeoutExpired, OSError) as e:
        logger.warning(f"Sequential contact sheet failed for {file_path}: {e}")
        return False
    if result.returncode != 0 or not tmp_path.exists() or tmp_path.stat().st_size == 0:
        logger.warning(
            f"Sequential contact sheet failed for {file_path}: "
            f"{result.stderr.decode(errors='replace')[:200]}"
        )
        return False
    return True


def contact_sheet_timestamps(
    duration_seconds: float,
    columns: int = SHEET_COLUMNS,
    rows: int = SHEET_ROWS,
) -> list[float]:
    """The timestamp of every tile in a contact sheet, in reading order.

    The sheet renderer is the source of truth: the full-size frame overlay
    must open the same moments the user clicked, not a guess made from the
    tile's position. Keep this function shared by both paths.
    """
    tiles = columns * rows
    if duration_seconds > 0:
        positions = signature_timestamps(duration_seconds, max(1, tiles - 4))[:tiles]
    else:
        positions = [0.0] * tiles
    if len(positions) < tiles:
        positions.extend([positions[-1] if positions else 0.0] * (tiles - len(positions)))
    return [float(value) for value in positions]


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _tile_is_complete(path: Path) -> bool:
    """True when a tile is a whole PNG, not a file cut off by a kill.

    A batch timeout can leave a partially written output behind. Handing
    that to xstack fails the whole compose, so an incomplete tile counts as
    missing and is retried or filled from a sibling.
    """
    try:
        if path.stat().st_size < 16:
            return False
        with path.open("rb") as handle:
            head = handle.read(8)
            handle.seek(-8, 2)
            tail = handle.read(8)
    except OSError:
        return False
    return head == PNG_SIGNATURE and b"IEND" in tail


def generate_contact_sheet(
    file_path: Path,
    duration_seconds: float,
    output_path: Path,
    ffmpeg_path: str = "ffmpeg",
    timeout_seconds: int = 120,
    columns: int = SHEET_COLUMNS,
    rows: int = SHEET_ROWS,
    tile_width: int = SHEET_TILE_WIDTH,
    tile_height: int = 180,
    tile_batch_size: int = SHEET_TILE_BATCH,
) -> bool:
    """Render a tiled contact-sheet JPEG for a video file.

    Tiles are extracted in batches of four, one input per seeked FFmpeg
    stream inside a single process, and composed with xstack. A batch writes
    one PNG per tile, so a stalled seek leaves the other three files usable;
    the holes are retried one input at a time. That keeps the failure
    isolation that made single-tile renders safe while removing most process
    spawns, which dominate a sheet on ordinary files.

    Tiles used to be rendered one input per process. That guaranteed a slow
    seek cost only its own tile, but a sheet paid thirteen process starts and
    a dozen PNG decodes. A real library's sheets took 4-8 seconds each, and
    a 4K x265 file could spend 30-40 seconds. Four-input batches measured
    about twice as fast on 640x360, 1080p and 4K x265 fixtures without
    coupling the tiles into one output.

    Args:
        timeout_seconds: Allowance for the whole render. Each batch gets a
            slice of it, and the xstack composes with what is left.
        tile_batch_size: Tiles extracted per FFmpeg process. A file already
            marked memory-heavy by an earlier pass falls back to one.

    Returns:
        True when a sheet image was written.
    """
    tiles = columns * rows
    positions = contact_sheet_timestamps(duration_seconds, columns, rows)

    # No cropdetect pass — it cost a whole extra ffmpeg seek+decode per
    # file; tiles keep any letterbox bars the source has (still useful
    # signal for review) and pad handles the aspect difference anyway
    scale_pad = (
        f"scale={tile_width}:{tile_height}:force_original_aspect_ratio=decrease,"
        f"pad={tile_width}:{tile_height}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
        # MJPEG requires full-range YUV — without this ffmpeg refuses to
        # encode ("Non full-range YUV is non-standard")
        "format=yuvj420p"
    )

    batch_size = max(1, min(tile_batch_size, tiles))
    if ffmpeg_pathological(str(file_path)):
        batch_size = 1

    tmp_dir = Path(tempfile.mkdtemp(prefix="vd_sheet_"))
    tile_paths = [tmp_dir / f"t{i}.png" for i in range(tiles)]
    tmp_path = output_path.with_name(output_path.name + ".tmp.jpg")
    try:
        if (
            duration_seconds > 0
            and duration_seconds <= _SEQUENTIAL_SHEET_MAX_SECONDS
            and not ffmpeg_pathological(str(file_path))
        ):
            if _render_sequential_sheet(
                file_path,
                positions,
                scale_pad,
                columns,
                tile_width,
                tile_height,
                ffmpeg_path,
                tmp_path,
                timeout_seconds,
            ):
                tmp_path.replace(output_path)
                return True
            tmp_path.unlink(missing_ok=True)
        # One budget for the whole render. A batch that cannot produce its
        # tiles inside its slice is dropped rather than allowed to spend
        # everything and leave the sheet unfinished
        deadline = time.monotonic() + timeout_seconds
        tile_budget = max(5.0, timeout_seconds / 3)
        # A single stalled batch may use at most half the sheet's allowance,
        # so the remaining rows still get a turn and the holes can be retried
        batch_budget = max(5.0, timeout_seconds / 2)
        missing: list[int] = []
        base = 0
        while base < tiles:
            # A batch that trips the RSS ceiling marks the file pathological
            # inside run_ffmpeg_bounded; the remaining rows go one input at a
            # time instead of paying the same kill again
            if batch_size > 1 and ffmpeg_pathological(str(file_path)):
                batch_size = 1
            remaining = deadline - time.monotonic()
            if remaining <= 1.0:
                missing.extend(range(base, tiles))
                logger.warning(
                    f"Contact sheet ran out of time after {base} of {tiles} tiles for {file_path}"
                )
                break
            indexes = list(range(base, min(base + batch_size, tiles)))
            args = [ffmpeg_path, "-v", "error", "-y"]
            for index in indexes:
                args += [
                    # Decode to the exact sample, not the nearest keyframe. The
                    # full-size frame overlay opens the same timestamp; keyframe
                    # snapping made the two cards show different moments for the
                    # same content, and made a clicked tile open a different frame
                    # than the tile displayed. Preview sheets pay a little more
                    # decode time for that consistency.
                    "-ss",
                    f"{positions[index]:.3f}",
                    "-i",
                    str(file_path),
                ]
            # 0:V, not 0:v — "0:v" is every video stream, and a file with
            # embedded cover art has two. Mapping both asked the image
            # muxer for two outputs from one path and it wrote neither.
            filters = ";".join(f"[{i}:V:0]{scale_pad}[v{i}]" for i in range(len(indexes)))
            args += ["-filter_complex", filters]
            for slot, index in enumerate(indexes):
                args += [
                    "-map",
                    f"[v{slot}]",
                    "-frames:v",
                    "1",
                    str(tile_paths[index]),
                ]
            try:
                result = run_ffmpeg_bounded(args, int(max(5.0, min(remaining, batch_budget))))
                if result.returncode != 0 and not any(
                    tile_paths[index].exists() for index in indexes
                ):
                    logger.warning(
                        f"Contact sheet batch {base} failed for {file_path}: "
                        f"{result.stderr.decode(errors='replace')[:200]}"
                    )
            except (subprocess.TimeoutExpired, OSError) as e:
                logger.warning(f"Contact sheet batch {base} failed for {file_path}: {e}")
            for index in indexes:
                if not _tile_is_complete(tile_paths[index]):
                    missing.append(index)
            base += len(indexes)

        # Holes get a second chance as single-input processes with what is
        # left of the allowance — the failure isolation of the old renderer
        for index in missing:
            remaining = deadline - time.monotonic()
            if remaining <= 1.0:
                logger.warning(
                    f"Contact sheet ran out of time retrying tile {index} for {file_path}"
                )
                break
            args = [
                ffmpeg_path,
                "-v",
                "error",
                "-y",
                "-ss",
                f"{positions[index]:.3f}",
                "-i",
                str(file_path),
                "-map",
                "0:V:0",
                "-frames:v",
                "1",
                "-vf",
                scale_pad,
                str(tile_paths[index]),
            ]
            try:
                run_ffmpeg_bounded(args, int(max(5.0, min(remaining, tile_budget))))
            except (subprocess.TimeoutExpired, OSError) as e:
                # One lost sample is not a lost sheet: the hole fills from a
                # sibling below, so carry on with the rest
                logger.warning(f"Contact sheet tile {index} failed for {file_path}: {e}")

        existing = [p for p in tile_paths if _tile_is_complete(p)]
        if not existing:
            return False
        for p in tile_paths:
            if not _tile_is_complete(p):
                shutil.copyfile(existing[0], p)

        inputs = "".join(f"[{i}:v]" for i in range(tiles))
        layout = "|".join(
            f"{(i % columns) * tile_width}_{(i // columns) * tile_height}" for i in range(tiles)
        )
        args = [ffmpeg_path, "-v", "error", "-y"]
        for p in tile_paths:
            args += ["-i", str(p)]
        args += [
            "-filter_complex",
            f"{inputs}xstack=inputs={tiles}:layout={layout}",
            "-frames:v",
            "1",
            "-max_muxing_queue_size",
            "128",
            "-q:v",
            "4",
            str(tmp_path),
        ]
        try:
            # Composing 12 PNGs is quick; what is left of the budget is
            # plenty for it, and a floor keeps a spent budget from being 0
            result = run_ffmpeg_bounded(args, int(max(5.0, deadline - time.monotonic())))
        except (subprocess.TimeoutExpired, OSError) as e:
            logger.warning(f"Contact sheet failed for {file_path}: {e}")
            return False
        if result.returncode != 0 or not tmp_path.exists():
            logger.warning(
                f"Contact sheet failed for {file_path}: "
                f"{result.stderr.decode(errors='replace')[:200]}"
            )
            return False
        tmp_path.replace(output_path)
        return True
    finally:
        tmp_path.unlink(missing_ok=True)
        shutil.rmtree(tmp_dir, ignore_errors=True)


def sheet_name(file_row: dict[str, Any]) -> str:
    """Cache-safe sheet filename: mtime and sampler version invalidate it."""
    return f"file_{file_row['id']}_{file_row['mtime_ns']}_v2.jpg"
