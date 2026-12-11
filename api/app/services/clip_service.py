"""Clip rendering and independent verification (Stage 6.3).

Rendering uses accurate input seeking + re-encode (never stream-copy) via
the existing FFmpeg discovery helpers. Verification composes the Stage 0
ffprobe/decode primitives: a clip is only ever reported valid after probe
metadata checks AND a full decode pass succeed.
"""

import logging
import math
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable, Optional

from e2mc.errors import VerifyError
from e2mc.render import ffmpeg as ffmpeg_module
from e2mc.verify.ffprobe import probe as ffprobe_probe

logger = logging.getLogger("e2mc.clips")

# Duration tolerance (Stage 6.3B): accurate-seek re-encodes land within a
# frame or two of the requested interval; observed container/stream deltas
# are <= 0.1s (AAC priming, edit lists, rounding). The tolerance is
#   max(0.25s, min(1.0s, 5% of requested), min(0.5s, 1.5 frame durations))
# The 0.25s floor absorbs priming/rounding without accepting materially
# wrong short clips (a 3.0s output for a 2.0s request fails); the 1.0s cap
# bounds long-clip tolerance; the frame term covers low-fps sources.
DURATION_TOLERANCE_FLOOR_SECONDS = 0.25
DURATION_TOLERANCE_FRACTION = 0.05
DURATION_TOLERANCE_CAP_SECONDS = 1.0
FRAME_TOLERANCE_FACTOR = 1.5
FRAME_TOLERANCE_CAP_SECONDS = 0.5


class ClipRenderError(Exception):
    """Controlled render/verify failure (client-safe message)."""


class ClipCancelled(Exception):
    """Cancellation was requested while rendering."""


def render_timeout_seconds(requested_duration: float) -> int:
    return int(min(1800, max(300, requested_duration * 6)))


def _terminate(proc: subprocess.Popen) -> None:
    try:
        proc.terminate()
    except OSError:
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def render_clip(
    *,
    source_path: Path,
    start: float,
    end: float,
    dest_tmp: Path,
    has_audio: bool,
    should_cancel: Callable[[], bool],
    timeout_seconds: int,
) -> None:
    """Render [start, end] from source_path to dest_tmp (H.264/AAC MP4).

    Accurate-seek re-encode: boundaries land on the exact requested frames.
    Raises ClipCancelled on cooperative cancellation, ClipRenderError on
    any encode failure. dest_tmp must carry a .mp4 suffix.
    """
    ffmpeg = ffmpeg_module.get_ffmpeg()
    if not ffmpeg:
        raise ClipRenderError("FFmpeg is not available on this system.")
    duration = end - start
    cmd = [
        ffmpeg,
        "-ss", f"{start:.3f}",
        "-i", str(source_path),
        "-t", f"{duration:.3f}",
        "-map", "0:v:0",
    ]
    if has_audio:
        cmd += ["-map", "0:a:0"]
    cmd += [
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-preset", "medium",
        "-crf", "18",
    ]
    if has_audio:
        cmd += ["-c:a", "aac", "-b:a", "160k"]
    cmd += ["-movflags", "+faststart", "-y", str(dest_tmp)]

    dest_tmp.parent.mkdir(parents=True, exist_ok=True)
    tail: deque[str] = deque(maxlen=50)
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
    except OSError as exc:
        raise ClipRenderError("Clip encoding could not start.") from exc

    def drain() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            tail.append(line.rstrip())

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout_seconds
    cancelled = False
    timed_out = False
    while proc.poll() is None:
        if should_cancel():
            cancelled = True
            _terminate(proc)
            break
        if time.monotonic() > deadline:
            timed_out = True
            _terminate(proc)
            break
        time.sleep(0.2)
    proc.wait(timeout=30)
    reader.join(timeout=5)

    if cancelled:
        raise ClipCancelled()
    if timed_out:
        raise ClipRenderError("Clip generation timed out.")
    if proc.returncode != 0:
        logger.warning("ffmpeg clip encode failed rc=%s tail=%s", proc.returncode, list(tail)[-5:])
        raise ClipRenderError("Clip encoding failed.")
    if not dest_tmp.is_file() or dest_tmp.stat().st_size == 0:
        raise ClipRenderError("Clip encoding produced no output.")


def _select_duration(fmt: dict, video: dict) -> Optional[float]:
    """Preferred duration: video-stream duration, else container duration.

    Only finite positive values qualify; start_time is never a duration.
    Returns None when neither source is usable.
    """
    for raw in (video.get("duration"), fmt.get("duration")):
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and value > 0:
            return value
    return None


def _stream_fps(video: dict) -> Optional[float]:
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = str(video.get(key) or "")
        try:
            if "/" in raw:
                num, _, den = raw.partition("/")
                den_f = float(den)
                if not den_f:
                    continue
                fps = float(num) / den_f
            else:
                fps = float(raw)
        except ValueError:
            continue
        if math.isfinite(fps) and fps > 0:
            return fps
    return None


def _duration_tolerance(requested_duration: float, fps: Optional[float]) -> float:
    tolerance = max(
        DURATION_TOLERANCE_FLOOR_SECONDS,
        min(DURATION_TOLERANCE_CAP_SECONDS, DURATION_TOLERANCE_FRACTION * requested_duration),
    )
    if fps:
        tolerance = max(
            tolerance,
            min(FRAME_TOLERANCE_CAP_SECONDS, FRAME_TOLERANCE_FACTOR / fps),
        )
    return tolerance


def _strict_decode_check(path: Path, timeout_seconds: int) -> None:
    """Full-decode integrity pass with strict error handling.

    The Stage 0 ``decode_check`` only inspects the ffmpeg exit code, but a
    plain decode can log corruption errors (truncated/corrupt packets in a
    faststart file whose moov metadata still probes correctly) and still
    exit 0. ``-xerror`` makes ffmpeg exit non-zero on the first decode
    error, which closes that gap. Output is drained into a bounded tail
    buffer so a pathological stderr stream cannot accumulate in memory.
    """
    ffmpeg = ffmpeg_module.get_ffmpeg()
    if not ffmpeg:
        raise ClipRenderError("Output verification failed: decode check failed.")
    cmd = [ffmpeg, "-xerror", "-v", "error", "-i", str(path), "-f", "null", "-"]
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True
        )
    except OSError as exc:
        raise ClipRenderError("Output verification failed: decode check failed.") from exc

    tail: deque[str] = deque(maxlen=50)

    def drain() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            tail.append(line.rstrip())

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout_seconds
    timed_out = False
    while proc.poll() is None:
        if time.monotonic() > deadline:
            timed_out = True
            _terminate(proc)
            break
        time.sleep(0.1)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
    reader.join(timeout=5)
    if timed_out:
        raise ClipRenderError("Output verification failed: decode timed out.")
    if proc.returncode != 0:
        logger.warning("strict decode failed rc=%s tail=%s", proc.returncode, list(tail)[-5:])
        raise ClipRenderError("Output verification failed: decode check failed.")


def _decode_timeout_seconds(requested_duration: float) -> int:
    return int(min(600, max(120, requested_duration * 4)))


def verify_clip(
    path: Path,
    *,
    requested_duration: float,
    expected_width: Optional[int],
    expected_height: Optional[int],
    has_audio: bool,
) -> dict:
    """Independently verify a rendered clip. Returns output metadata."""
    if not path.is_file() or path.stat().st_size == 0:
        raise ClipRenderError("Output verification failed.")
    try:
        info = ffprobe_probe(path)
    except VerifyError as exc:
        raise ClipRenderError("Output verification failed.") from exc
    streams = info.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise ClipRenderError("Output verification failed: no video stream.")
    if video.get("codec_name") != "h264":
        raise ClipRenderError("Output verification failed: unexpected video codec.")
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if width <= 0 or height <= 0:
        raise ClipRenderError("Output verification failed: invalid dimensions.")
    if expected_width is not None and width != int(expected_width):
        raise ClipRenderError("Output verification failed: dimension mismatch.")
    if expected_height is not None and height != int(expected_height):
        raise ClipRenderError("Output verification failed: dimension mismatch.")

    fmt = info.get("format") or {}
    container = fmt.get("format_name") or ""
    if "mp4" not in container:
        raise ClipRenderError("Output verification failed: unexpected container.")
    if (
        isinstance(requested_duration, bool)
        or not isinstance(requested_duration, (int, float))
        or not math.isfinite(float(requested_duration))
        or float(requested_duration) <= 0
    ):
        raise ClipRenderError("Output verification failed: invalid duration.")
    duration = _select_duration(fmt, video)
    if duration is None:
        raise ClipRenderError("Output verification failed: invalid duration.")
    tolerance = _duration_tolerance(float(requested_duration), _stream_fps(video))
    if abs(duration - float(requested_duration)) > tolerance:
        raise ClipRenderError("Output verification failed: duration mismatch.")

    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    audio_codec = audio.get("codec_name") if audio else None
    if has_audio:
        if audio is None or audio_codec != "aac":
            raise ClipRenderError("Output verification failed: audio stream missing or invalid.")
    elif audio is not None:
        raise ClipRenderError("Output verification failed: unexpected audio stream.")

    _strict_decode_check(path, _decode_timeout_seconds(float(requested_duration)))

    return {
        "duration_seconds": round(duration, 3),
        "width": width,
        "height": height,
        "container": container,
        "video_codec": video.get("codec_name"),
        "audio_codec": audio_codec,
        "size_bytes": path.stat().st_size,
    }
