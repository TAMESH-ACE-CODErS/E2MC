"""FFprobe-based output verification (Stage 0)."""

import json
import subprocess
from typing import Optional

from ..errors import VerifyError
from ..render.ffmpeg import get_ffmpeg as get_ffmpeg_bin
from ..render import ffmpeg as ffmpeg_module


def probe(path) -> dict:
    proc = subprocess.run(
        [
            ffmpeg_module.get_ffprobe(),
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


def verify_output(path, width: int, height: int) -> None:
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
    proc = subprocess.run(
        [ffmpeg_module.get_ffmpeg(), "-v", "error", "-i", str(path), "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise VerifyError(f"{path}: decode validation failed: {proc.stderr.strip()}")


def decode_check(path) -> None:
    proc = subprocess.run(
        [ffmpeg_module.get_ffmpeg(), "-v", "error", "-i", str(path), "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise VerifyError(f"Decode validation failed for {path}: {proc.stderr.strip()}")
