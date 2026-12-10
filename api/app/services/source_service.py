"""Source ingestion phases (Stage 6.1): probe, audio, scenes, thumbnails.

Checkpoint files land in ``work/`` via tmp-write + ``os.replace`` so an
interrupted run resumes from the last completed phase. All ffmpeg access
goes through the existing Stage 0 helpers (bundled/static binaries).
"""

import json
import os
import re
import shutil
from pathlib import Path
from typing import Optional

from e2mc.render import ffmpeg as ffmpeg_module
from e2mc.verify.ffprobe import probe as ffprobe_probe

SCENE_THRESHOLD = 0.4
SCENE_MIN_GAP_SECONDS = 1.0
MAX_SCENES = 500
MAX_THUMBNAILS = 100
THUMB_WIDTH = 320


class SourceIngestError(Exception):
    """Controlled phase failure (message is client-safe after redaction)."""


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read_checkpoint(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_checkpoint(path: Path, payload: dict) -> None:
    _atomic_write_json(path, payload)


def probe_media(path: Path) -> dict:
    """Normalize ffprobe output into the contract media summary."""
    try:
        info = ffprobe_probe(path)
    except Exception as exc:  # VerifyError etc. — message redacted by worker
        raise SourceIngestError(f"Could not probe source media: {exc}") from exc
    streams = info.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise SourceIngestError("Source has no video stream.")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = info.get("format") or {}

    def _fps(stream: dict) -> Optional[float]:
        for key in ("avg_frame_rate", "r_frame_rate"):
            raw = str(stream.get(key) or "")
            if "/" in raw:
                num, _, den = raw.partition("/")
                try:
                    den_f = float(den)
                    if den_f:
                        return round(float(num) / den_f, 3)
                except ValueError:
                    continue
            else:
                try:
                    return round(float(raw), 3)
                except ValueError:
                    continue
        return None

    def _duration(*values) -> float:
        for v in values:
            try:
                if v is not None and float(v) > 0:
                    return round(float(v), 3)
            except (TypeError, ValueError):
                continue
        return 0.0

    return {
        "container": fmt.get("format_name") or Path(path).suffix.lstrip("."),
        "duration_seconds": _duration(fmt.get("duration"), video.get("duration"), audio.get("duration") if audio else None),
        "width": int(video.get("width") or 0),
        "height": int(video.get("height") or 0),
        "fps": _fps(video),
        "video_codec": video.get("codec_name"),
        "audio_codec": audio.get("codec_name") if audio else None,
        "sample_rate": int(audio["sample_rate"]) if audio and str(audio.get("sample_rate", "")).isdigit() else None,
        "channels": int(audio["channels"]) if audio and isinstance(audio.get("channels"), int) else None,
        "has_audio": audio is not None,
    }


def extract_audio(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.stem}.tmp{dest.suffix}")
    cmd = [
        ffmpeg_module.get_ffmpeg() or "ffmpeg",
        "-i", str(source),
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        "-y", str(tmp),
    ]
    result = ffmpeg_module.run(cmd, timeout=1800)
    if result.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise SourceIngestError("Audio extraction failed.")
    os.replace(tmp, dest)


_PTS_TIME_RE = re.compile(r"pts_time:([0-9.]+)")


def detect_scenes(source: Path, duration_seconds: float) -> tuple[list[dict], bool]:
    """Scene boundaries via FFmpeg scene scoring at source frame rate,
    after downscaling for efficiency. Returns (scenes, truncated)."""
    cmd = [
        ffmpeg_module.get_ffmpeg() or "ffmpeg",
        "-i", str(source),
        "-vf", f"scale={THUMB_WIDTH}:-2,select='gt(scene,{SCENE_THRESHOLD})',showinfo",
        "-vsync", "vfr", "-f", "null", "-",
    ]
    timeout = int(min(1800, max(300, duration_seconds * 2))) if duration_seconds > 0 else 600
    result = ffmpeg_module.run(cmd, timeout=timeout)
    if result.returncode != 0:
        raise SourceIngestError("Scene detection failed.")

    boundaries: list[float] = []
    for match in _PTS_TIME_RE.finditer(result.stderr or ""):
        t = round(float(match.group(1)), 3)
        if t <= 0:
            continue
        if boundaries and t - boundaries[-1] < SCENE_MIN_GAP_SECONDS:
            continue
        boundaries.append(t)

    truncated = len(boundaries) > MAX_SCENES
    boundaries = boundaries[:MAX_SCENES]
    scenes: list[dict] = []
    starts = [0.0] + boundaries
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else duration_seconds
        scenes.append(
            {
                "index": i,
                "start": round(start, 3),
                "end": round(end, 3),
                "duration_seconds": round(end - start, 3),
                "thumbnail": None,
            }
        )
    return scenes, truncated


def make_thumbnail(source: Path, at_seconds: float, dest: Path) -> Optional[str]:
    """Extract one scaled keyframe; returns dest name or None on failure."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.stem}.tmp{dest.suffix}")
    cmd = [
        ffmpeg_module.get_ffmpeg() or "ffmpeg",
        "-ss", f"{max(0.0, at_seconds):.3f}",
        "-i", str(source),
        "-frames:v", "1",
        "-vf", f"scale={THUMB_WIDTH}:-2",
        "-y", str(tmp),
    ]
    try:
        result = ffmpeg_module.run(cmd, timeout=120)
        if result.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
            tmp.unlink(missing_ok=True)
            return None
        os.replace(tmp, dest)
    except Exception:  # noqa: BLE001 - thumbnails are best-effort
        tmp.unlink(missing_ok=True)
        return None
    return dest.name


def tool_versions() -> dict:
    versions: dict = {}
    for label, exe in (("ffmpeg", ffmpeg_module.get_ffmpeg()), ("ffprobe", ffmpeg_module.get_ffprobe())):
        if not exe:
            versions[label] = None
            continue
        try:
            result = ffmpeg_module.run([exe, "-version"], timeout=30)
            first = (result.stdout or "").splitlines()[0] if result.stdout else ""
            versions[label] = first.strip() or None
        except Exception:  # noqa: BLE001
            versions[label] = None
    return versions


def free_space_ok(directory: Path, needed_minimum: int) -> bool:
    try:
        return shutil.disk_usage(directory).free >= needed_minimum
    except OSError:
        return True
