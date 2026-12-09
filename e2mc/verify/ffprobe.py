"""FFprobe-based output verification (Stage 0)."""

import json
import subprocess
from pathlib import Path
from typing import Optional

from ..errors import VerifyError
from ..render.ffmpeg import get_ffmpeg as get_ffmpeg_bin
from ..render import ffmpeg as ffmpeg_module


def probe(path) -> dict:
    exe = ffmpeg_module.get_ffprobe()
    if not exe:
        raise VerifyError("FFprobe executable not found. Install it: winget install --id ffmpeg --accept-source-agreements --disable-interactivity -e")
    proc = subprocess.run(
        [
            exe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_streams",
            "-show_format",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise VerifyError(f"FFprobe failed for {path}: {proc.stderr.strip()}")
    try:
        return json.loads(proc.stdout)
    except ValueError as exc:
        raise VerifyError(f"FFprobe returned invalid JSON for {path}: {exc}") from exc


def verify_output(path, width: int, height: int, expected_duration: Optional[float] = None) -> None:
    p = Path(path)
    if not p.exists() or p.stat().st_size <= 0:
        raise VerifyError(f"{path}: output file is missing or empty.")
    info = probe(path)
    streams = info.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise VerifyError(f"{path}: no video stream found.")
    if video.get("codec_name") != "h264":
        raise VerifyError(f"{path}: expected h264 codec, got {video.get('codec_name')!r}.")
    w = int(video.get("width") or 0)
    h = int(video.get("height") or 0)
    if w != width or h != height:
        raise VerifyError(f"{path}: resolution mismatch, expected {width}x{height}, got {w}x{h}.")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio is None:
        raise VerifyError(f"{path}: no audio stream found.")
    fmt = info.get("format") or {}
    duration = float(fmt.get("duration") or 0.0)
    if duration <= 0:
        raise VerifyError(f"{path}: non-positive duration {duration}.")
    if expected_duration is not None and abs(duration - float(expected_duration)) > 0.05:
        raise VerifyError(f"{path}: duration mismatch, expected {expected_duration}, got {duration}.")
    video_duration = video.get("duration")
    if expected_duration is not None and video_duration is not None:
        if abs(float(video_duration) - float(expected_duration)) > 0.05:
            raise VerifyError(f"{path}: video stream duration mismatch, expected {expected_duration}, got {video_duration}.")
    proc = subprocess.run(
        [ffmpeg_module.get_ffmpeg(), "-v", "error", "-i", str(path), "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise VerifyError(f"{path}: decode validation failed: {proc.stderr.strip()}")


def decode_check(path) -> None:
    exe = ffmpeg_module.get_ffmpeg()
    if not exe:
        raise VerifyError("FFmpeg executable not found. Install it: winget install --id ffmpeg --accept-source-agreements --disable-interactivity -e")
    proc = subprocess.run(
        [exe, "-v", "error", "-i", str(path), "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise VerifyError(f"Decode validation failed for {path}: {proc.stderr.strip()}")
