import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXPORTS_DIR = PROJECT_ROOT / "exports"
WORK_DIR = PROJECT_ROOT / "tmp"
RENDER_SUBDIR = "render"
JOBS_SUBDIR = "jobs"


def get_exports_dir() -> Path:
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    return EXPORTS_DIR


def get_work_dir() -> Path:
    d = WORK_DIR / RENDER_SUBDIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_jobs_dir() -> Path:
    d = WORK_DIR / JOBS_SUBDIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_ffmpeg_path() -> str:
    return shutil.which("ffmpeg") or "ffmpeg"


def get_ffprobe_path() -> str:
    return shutil.which("ffprobe") or "ffprobe"
