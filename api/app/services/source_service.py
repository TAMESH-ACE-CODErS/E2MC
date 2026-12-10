"""Source ingestion phases (Stage 6.1): probe, audio, scenes, thumbnails.

Checkpoint files land in ``work/`` via tmp-write + ``os.replace`` so an
interrupted run resumes from the last completed phase. All ffmpeg access
goes through the existing Stage 0 helpers (bundled/static binaries).
"""

import hashlib
import json
import math
import os
import re
import shutil
from pathlib import Path
from typing import Optional

from e2mc.render import ffmpeg as ffmpeg_module
from e2mc.verify.ffprobe import probe as ffprobe_probe

from .transcription import MAX_SEGMENTS as _MAX_TRANSCRIPT_SEGMENTS
from .transcription import MAX_SEGMENT_CHARS as _MAX_SEGMENT_CHARS

SCENE_MIN_GAP_SECONDS = 1.0
MAX_SCENES = 500
MAX_THUMBNAILS = 100
THUMB_WIDTH = 320

# Stage 6.1B: per-frame temporal-difference detector. Score = mean absolute
# per-pixel difference (max over Y/U/V planes, 0-255 scale) between
# consecutive 160px-wide frames. Calibrated on synthetic fixtures: genuine
# cuts score >= 129, worst observed non-cut motion (testsrc2) peaks at 15.2.
DETECTOR_VERSION = "mad-v1"
SCENE_WIDTH = 160
SCENE_DIFF_THRESHOLD = 20.0

# Checkpoint configuration versions. Bumping any of these invalidates the
# affected checkpoints (and, via chaining, their downstream dependents).
PROBE_VERSION = "probe-v1"
AUDIO_EXTRACT_VERSION = "audio16k-mono-v1"
FINGERPRINT_VERSION = 1
_MAX_CHECKPOINT_BYTES = 8 * 1024 * 1024


class SourceIngestError(Exception):
    """Controlled phase failure (message is client-safe after redaction)."""


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read_checkpoint(path: Path) -> Optional[dict]:
    try:
        if path.stat().st_size > _MAX_CHECKPOINT_BYTES:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_checkpoint(path: Path, payload: dict) -> None:
    _atomic_write_json(path, payload)


# --- Stage 6.1B: configuration fingerprints -------------------------------
# Every checkpoint records a deterministic fingerprint of its producing
# configuration, chained to its upstream checkpoint so a mismatch upstream
# invalidates downstream dependents while unrelated branches are preserved.
# Fingerprints are hashes only — no credentials or secrets are stored.


def _fingerprint(payload: dict) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def probe_fingerprint(sha256: str) -> str:
    return _fingerprint(
        {"v": FINGERPRINT_VERSION, "kind": "probe", "sha256": sha256, "version": PROBE_VERSION}
    )


def audio_fingerprint(sha256: str, probe_fp: str) -> str:
    return _fingerprint(
        {
            "v": FINGERPRINT_VERSION,
            "kind": "audio",
            "sha256": sha256,
            "probe": probe_fp,
            "version": AUDIO_EXTRACT_VERSION,
        }
    )


def transcript_fingerprint(
    sha256: str, audio_fp: str, engine: Optional[str], model: Optional[str], base_url: str
) -> str:
    # Only a hash of the endpoint URL is recorded — never the URL itself,
    # and never any credential.
    base_hash = hashlib.sha256((base_url or "").encode("utf-8")).hexdigest()[:16]
    return _fingerprint(
        {
            "v": FINGERPRINT_VERSION,
            "kind": "transcript",
            "sha256": sha256,
            "audio": audio_fp,
            "engine": engine,
            "model": model,
            "base": base_hash,
        }
    )


def scenes_fingerprint(sha256: str, probe_fp: str) -> str:
    return _fingerprint(
        {
            "v": FINGERPRINT_VERSION,
            "kind": "scenes",
            "sha256": sha256,
            "probe": probe_fp,
            "detector": DETECTOR_VERSION,
            "width": SCENE_WIDTH,
            "threshold": SCENE_DIFF_THRESHOLD,
            "merge_gap": SCENE_MIN_GAP_SECONDS,
        }
    )


# --- Stage 6.1B: checkpoint semantic validation ---------------------------


def _finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _positive_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate_media_dict(media) -> bool:
    """Structural/semantic invariants for a probe media summary."""
    if not isinstance(media, dict):
        return False
    duration = media.get("duration_seconds")
    if not _finite_number(duration) or float(duration) <= 0:
        return False
    if not _positive_int(media.get("width")) or not _positive_int(media.get("height")):
        return False
    fps = media.get("fps")
    if fps is not None and not (_finite_number(fps) and float(fps) > 0):
        return False
    if not isinstance(media.get("has_audio"), bool):
        return False
    if media["has_audio"]:
        if not isinstance(media.get("audio_codec"), str) or not media["audio_codec"]:
            return False
        sample_rate = media.get("sample_rate")
        if sample_rate is not None and not _positive_int(sample_rate):
            return False
        channels = media.get("channels")
        if channels is not None and not _positive_int(channels):
            return False
    else:
        if (
            media.get("audio_codec") is not None
            or media.get("sample_rate") is not None
            or media.get("channels") is not None
        ):
            return False
    for key in ("video_codec", "container"):
        value = media.get(key)
        if value is not None and not isinstance(value, str):
            return False
    return True


def validate_transcript_dict(transcript, duration_seconds) -> bool:
    if not isinstance(transcript, dict):
        return False
    status = transcript.get("status")
    if status not in ("ok", "unavailable"):
        return False
    engine, model = transcript.get("engine"), transcript.get("model")
    if engine is not None and not isinstance(engine, str):
        return False
    if model is not None and not isinstance(model, str):
        return False
    if status == "ok" and (not engine or not model):
        return False
    segments = transcript.get("segments")
    if not isinstance(segments, list) or len(segments) > _MAX_TRANSCRIPT_SEGMENTS:
        return False
    if not _finite_number(duration_seconds) or float(duration_seconds) <= 0:
        return False
    previous_end = 0.0
    for segment in segments:
        if not isinstance(segment, dict):
            return False
        start, end, text = segment.get("start"), segment.get("end"), segment.get("text")
        if not (_finite_number(start) and _finite_number(end)):
            return False
        if not isinstance(text, str) or not text.strip() or len(text) > _MAX_SEGMENT_CHARS:
            return False
        if float(start) < previous_end or float(end) <= float(start):
            return False
        if float(end) > float(duration_seconds) + 0.5:
            return False
        previous_end = float(end)
    return True


_THUMB_RE = re.compile(r"^thumbs/\d{4}\.jpg$")


def validate_scenes_list(scenes, duration_seconds, source_dir: Path) -> bool:
    if not isinstance(scenes, list) or not (1 <= len(scenes) <= MAX_SCENES + 1):
        return False
    if not _finite_number(duration_seconds) or float(duration_seconds) <= 0:
        return False
    duration = float(duration_seconds)
    base = source_dir.resolve()
    previous = None
    for i, scene in enumerate(scenes):
        if not isinstance(scene, dict) or scene.get("index") != i:
            return False
        start, end = scene.get("start"), scene.get("end")
        if not (_finite_number(start) and _finite_number(end)):
            return False
        start, end = float(start), float(end)
        if i == 0 and start != 0.0:
            return False
        if not (0.0 <= start < end <= duration + 0.001):
            return False
        span = scene.get("duration_seconds")
        if not _finite_number(span) or abs(float(span) - (end - start)) > 0.002:
            return False
        if previous is not None:
            if abs(previous[1] - start) > 0.001:  # contiguity
                return False
            if start - previous[0] < SCENE_MIN_GAP_SECONDS - 0.001:
                return False
        thumbnail = scene.get("thumbnail")
        if thumbnail is not None:
            if not isinstance(thumbnail, str) or not _THUMB_RE.match(thumbnail):
                return False
            target = (source_dir / thumbnail).resolve()
            if not target.is_relative_to(base) or not target.is_file():
                return False
        previous = (start, end)
    if previous is None or abs(previous[1] - duration) > 0.001:
        return False
    return True


def load_probe_checkpoint(cp, sha256: str, fingerprint: str) -> Optional[dict]:
    if not isinstance(cp, dict):
        return None
    if cp.get("sha256") != sha256 or cp.get("fingerprint") != fingerprint:
        return None
    media = cp.get("media")
    return media if validate_media_dict(media) else None


def load_audio_checkpoint(cp, sha256: str, fingerprint: str, media: dict) -> Optional[bool]:
    """Return the validated ``skipped`` flag, or None if not reusable."""
    if not isinstance(cp, dict):
        return None
    if cp.get("sha256") != sha256 or cp.get("fingerprint") != fingerprint:
        return None
    skipped = cp.get("skipped")
    if not isinstance(skipped, bool):
        return None
    if skipped != (not media.get("has_audio")):
        return None
    return skipped


def load_transcript_checkpoint(cp, sha256: str, fingerprint: str, duration_seconds) -> Optional[dict]:
    if not isinstance(cp, dict):
        return None
    if cp.get("sha256") != sha256 or cp.get("fingerprint") != fingerprint:
        return None
    transcript = {
        "status": cp.get("status"),
        "engine": cp.get("engine"),
        "model": cp.get("model"),
        "segments": cp.get("segments"),
    }
    return transcript if validate_transcript_dict(transcript, duration_seconds) else None


def load_scenes_checkpoint(cp, sha256: str, fingerprint: str, duration_seconds, source_dir: Path):
    if not isinstance(cp, dict):
        return None
    if cp.get("sha256") != sha256 or cp.get("fingerprint") != fingerprint:
        return None
    if not isinstance(cp.get("truncated"), bool):
        return None
    scenes = cp.get("scenes")
    if not validate_scenes_list(scenes, duration_seconds, source_dir):
        return None
    return scenes, bool(cp["truncated"])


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


_DIFF_PTS_RE = re.compile(r"pts_time:([0-9]+(?:\.[0-9]*)?)")
_DIFF_STAT_RE = re.compile(r"lavfi\.signalstats\.(YAVG|UAVG|VAVG)=([0-9]+(?:\.[0-9]*)?)")


def _stream_frame_scores(cmd: list[str], timeout: int) -> dict[float, float]:
    """Run the difference pipeline, streaming stderr line-by-line.

    Returns {pts_seconds: max-plane mean abs diff}. ``tblend=difference``
    emits |frame - previous frame| per plane; ``signalstats`` reports each
    plane's mean; the score is the max of Y/U/V means (0-255), so
    isoluminant chroma changes also count. Memory stays bounded regardless
    of source length: only per-frame scores (small floats) are retained.
    Note: repeated ``key=`` options on metadata=print only emit the last
    key in this FFmpeg build, so stats are read unfiltered.
    """
    import subprocess
    import time

    proc = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True
    )
    scores: dict[float, float] = {}
    pts: Optional[float] = None
    deadline = time.monotonic() + timeout
    timed_out = False
    try:
        lines = 0
        assert proc.stderr is not None
        for line in proc.stderr:
            match = _DIFF_PTS_RE.search(line)
            if match:
                pts = float(match.group(1))
            else:
                match = _DIFF_STAT_RE.search(line)
                if match and pts is not None:
                    value = float(match.group(2))
                    if value > scores.get(pts, -1.0):
                        scores[pts] = value
            lines += 1
            if lines % 512 == 0 and time.monotonic() > deadline:
                timed_out = True
                proc.kill()
                break
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            proc.wait(timeout=10)
    except Exception:
        proc.kill()
        raise
    if timed_out:
        raise SourceIngestError("Scene detection timed out.")
    if proc.returncode != 0:
        raise SourceIngestError("Scene detection failed.")
    return scores


def detect_scenes(source: Path, duration_seconds: float) -> tuple[list[dict], bool]:
    """Scene boundaries via per-frame temporal differences at source frame
    rate, computed FFmpeg-side on downscaled frames (bounded memory/CPU).

    Unlike FFmpeg's scene-score filters — which empirically miss transitions
    between single-frame shots — consecutive-frame differences fire on every
    genuine cut. Returns (scenes, truncated)."""
    filt = f"scale={SCENE_WIDTH}:-2,tblend=all_mode=difference,signalstats,metadata=mode=print"
    cmd = [
        ffmpeg_module.get_ffmpeg() or "ffmpeg",
        "-i", str(source),
        "-vf", filt,
        "-vsync", "vfr", "-f", "null", "-",
    ]
    timeout = int(min(1800, max(300, duration_seconds * 2))) if duration_seconds > 0 else 600
    scores = _stream_frame_scores(cmd, timeout)
    if not scores:
        raise SourceIngestError("Scene detection produced no frame data.")

    boundaries: list[float] = []
    for t in sorted(scores):
        if t <= 0 or scores[t] <= SCENE_DIFF_THRESHOLD:
            continue
        t = round(float(t), 3)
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


def _executable_version(exe: Optional[str], label: str) -> Optional[str]:
    """Version token of an FFmpeg-family executable, labelled by *label*.

    The bundled static ``ffprobe.EXE`` prints an "ffmpeg version ..." banner
    line, so the label must come from the caller, not the banner text.
    """
    if not exe:
        return None
    try:
        result = ffmpeg_module.run([exe, "-version"], timeout=30)
        lines = (result.stdout or "").splitlines()
        parts = lines[0].split() if lines else []
        if "version" in parts:
            index = parts.index("version")
            if index + 1 < len(parts):
                return f"{label} version {parts[index + 1]}"
        return None
    except Exception:  # noqa: BLE001
        return None


def tool_versions() -> dict:
    return {
        "ffmpeg": _executable_version(ffmpeg_module.get_ffmpeg(), "ffmpeg"),
        "ffprobe": _executable_version(ffmpeg_module.get_ffprobe(), "ffprobe"),
    }


def free_space_ok(directory: Path, needed_minimum: int) -> bool:
    try:
        return shutil.disk_usage(directory).free >= needed_minimum
    except OSError:
        return True
