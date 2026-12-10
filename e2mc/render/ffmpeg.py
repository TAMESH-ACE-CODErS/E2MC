import shutil
import subprocess
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from ..errors import RenderError

FPS = 30
_paths_ready = False


def _ensure_binaries_on_path() -> None:
    """Resolve FFmpeg/FFprobe from PATH, falling back to the static-ffmpeg package."""
    global _paths_ready
    if _paths_ready:
        return
    _paths_ready = True
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return
    try:
        import static_ffmpeg

        static_ffmpeg.add_paths(weak=True)
    except Exception:  # noqa: BLE001 - best effort; callers report missing binaries
        pass


def get_ffmpeg() -> Optional[str]:
    _ensure_binaries_on_path()
    return shutil.which("ffmpeg")


def get_ffprobe() -> Optional[str]:
    _ensure_binaries_on_path()
    return shutil.which("ffprobe")


def run(cmd: Sequence[str], timeout: Optional[float] = None) -> subprocess.CompletedProcess:
    exe = get_ffmpeg()
    if not exe:
        raise RenderError("FFmpeg executable not found. Install it: winget install --id ffmpeg --accept-source-agreements --disable-interactivity -e")
    command = [exe] + list(cmd)[1:]
    try:
        return subprocess.run(command, capture_output=True, text=True, check=False, timeout=timeout)
    except FileNotFoundError as exc:
        raise RenderError("FFmpeg executable not found. Install it: winget install --id ffmpeg --accept-source-agreements --disable-interactivity -e") from exc
    except subprocess.TimeoutExpired as exc:
        raise RenderError("FFmpeg process timed out.") from exc


def drawtext_escape(text: str) -> str:
    """Legacy escape for inline drawtext text. Prefer textfile= for user content."""
    return str(text).replace("\\", "\\\\").replace(":", "\\:")


def subtitle_text_path(output_path: Path) -> Path:
    """Path of the temporary subtitle text file for a scene clip."""
    return output_path.with_name(output_path.stem + ".subtitle.txt")


def write_subtitle_file(output_path: Path, subtitle: str) -> Path:
    path = subtitle_text_path(output_path)
    path.write_text(subtitle, encoding="utf-8")
    return path


def _escape_filter_path(path: Path) -> str:
    """Escape a path for use as an FFmpeg filter option value."""
    return str(path).replace("\\", "/").replace(":", "\\:")


def build_scene_video_command(
    image_path: Path,
    output_path: Path,
    duration_seconds: float,
    width: int,
    height: int,
    subtitle: Optional[str],
) -> List[str]:
    frames = max(2, int(round(duration_seconds * FPS)))
    vf = f"zoompan=z='min(zoom+0.001*on,1.2)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:d={frames}:fps={FPS}"
    if subtitle:
        subtitle_file = write_subtitle_file(output_path, subtitle)
        vf += (
            f",drawtext=textfile='{_escape_filter_path(subtitle_file)}':expansion=none"
            ":fontsize=48:fontcolor=white@0.9:box=1:boxcolor=black@0.6:boxborderw=10"
            ":x=(w-text_w)/2:y=(h-text_h)/2"
        )
    return [
        get_ffmpeg() or "ffmpeg",
        "-y",
        "-loop",
        "1",
        "-framerate",
        str(FPS),
        "-i",
        str(image_path),
        "-frames:v",
        str(frames),
        "-t",
        str(duration_seconds),
        "-vf",
        vf,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-an",
        str(output_path),
    ]


def write_concat_file(entries: List[Tuple[Path, float]], list_path: Path) -> None:
    lines = ["ffconcat version 1.0"]
    for path, duration in entries:
        lines.append(f"file '{path}'")
        lines.append(f"duration {duration:.3f}")
    list_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def mux_command(list_path: Path, audio_path: Path, output: Path) -> List[str]:
    return [
        get_ffmpeg() or "ffmpeg",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(list_path),
        "-i",
        str(audio_path),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-shortest",
        str(output),
    ]


def mux_direct_command(video_path: Path, audio_path: Path, output: Path) -> List[str]:
    return [
        get_ffmpeg() or "ffmpeg",
        "-y",
        "-i",
        str(video_path),
        "-i",
        str(audio_path),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-shortest",
        str(output),
    ]
