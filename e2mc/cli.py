import argparse
import hashlib
import json
import os
import sys
import uuid
from pathlib import Path
from . import config
from .errors import E2MCError, RenderError, VerifyError
from .sources import assets, document as document_model
from .sources.document import SCENE_ID_PATTERN, Document
from .timeline import storyboard
from .render import ffmpeg as ffmpeg_module
from .render import jobs as job_module
from .verify import ffprobe as verify_module


def _fingerprint(path) -> str:
    h = hashlib.sha256()
    h.update(str(path).encode("utf-8"))
    h.update(Path(path).read_bytes())
    return h.hexdigest()


def _write_wav(path: Path, data: bytes, sample_rate: int = 44100) -> None:
    import wave

    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(data)


def _image_path_for(scene, work_dir: Path, job_id: str, width: int, height: int) -> Path:
    if scene.image.type == "generated":
        p = work_dir / f"{job_id}_{scene.id}_{width}x{height}.png"
        assets.generate_image(width, height, scene.image.seed).save(str(p))
        return p
    return Path(scene.image.path)


def _render_scene(
    job_id: str,
    scene,
    width: int,
    height: int,
    work_dir: Path,
    job,
    doc_fp: str = "",
    duration_override: float = None,
) -> Path:
    # Defense in depth: the document loader already rejects unsafe ids.
    if not SCENE_ID_PATTERN.fullmatch(scene.id or ""):
        raise RenderError(f"Refusing to render scene with unsafe id: {scene.id!r}.")
    clip = work_dir / f"{doc_fp}_{scene.id}.mp4" if doc_fp else work_dir / f"{job_id}_{scene.id}.mp4"
    duration = duration_override if duration_override is not None else scene.duration_seconds
    image_path = _image_path_for(scene, work_dir, job_id, width, height)
    cmd = ffmpeg_module.build_scene_video_command(image_path, clip, duration, width, height, scene.subtitle)
    try:
        proc = ffmpeg_module.run(cmd, timeout=300)
    finally:
        ffmpeg_module.subtitle_text_path(clip).unlink(missing_ok=True)
    if proc.returncode != 0:
        job.state = "FAILED"
        job.error = (proc.stderr or proc.stdout or "").strip()[-8000:]
        job.save(config.get_jobs_dir() / f"{job.fingerprint}.json")
        raise RenderError(f"Scene {scene.id} render failed: {(proc.stderr or proc.stdout or '').strip()[:2000]}")
    return clip


def _clip_usable(clip: Path, expected_duration: float) -> bool:
    if not clip.exists() or clip.stat().st_size <= 1024:
        return False
    try:
        info = verify_module.probe(clip)
    except Exception:  # noqa: BLE001
        return False
    video = next((s for s in (info.get("streams") or []) if s.get("codec_type") == "video"), None)
    if video is None:
        return False
    try:
        duration = float(video.get("duration") or 0.0)
    except (TypeError, ValueError):
        return False
    return abs(duration - float(expected_duration)) <= 0.5


def render_document(source_path, document: Document, work_dir: Path, exports_dir: Path) -> dict:
    doc_fp = _fingerprint(source_path)
    jobs_dir = config.get_jobs_dir()
    job = job_module.Job.load(jobs_dir / f"{doc_fp}.json")

    final_doc = exports_dir / Path(document.documentary.output_path).name
    final_short = exports_dir / Path(document.short.output_path).name

    if job is not None and job.state == "COMPLETED" and job.fingerprint == doc_fp:
        if final_doc.exists() and final_short.exists():
            try:
                verify_module.verify_output(final_doc, document.documentary.width, document.documentary.height, document.documentary.duration_seconds)
                verify_module.verify_output(final_short, document.short.width, document.short.height, document.short.duration_seconds)
                job.error = None
                job.save(jobs_dir / f"{doc_fp}.json")
                return {"documentary": str(final_doc), "short": str(final_short), "skipped": True, "job_state": "COMPLETED"}
            except VerifyError:
                pass  # existing exports are invalid -> re-render instead of trusting them

    if job is None:
        job = job_module.Job(id=uuid.uuid4().hex, state="QUEUED", document_path=str(source_path), fingerprint=doc_fp)
    job.fingerprint = doc_fp
    job.document_path = str(source_path)

    work_dir.mkdir(parents=True, exist_ok=True)
    job_id = job.id
    job.state = "RUNNING"
    job.save(jobs_dir / f"{doc_fp}.json")

    try:
        ordered = storyboard.ordered_scenes(document)
        clips = []
        completed = set(job.completed_scenes) if job else set()
        for scene in ordered:
            clip = work_dir / f"{doc_fp}_{scene.id}.mp4"
            if scene.id in completed and _clip_usable(clip, scene.duration_seconds):
                clips.append((clip, scene.duration_seconds))
                continue
            clip = _render_scene(job_id, scene, document.documentary.width, document.documentary.height, work_dir, job, doc_fp)
            completed.add(scene.id)
            job.completed_scenes = sorted(completed)
            job.scene_id = scene.id
            job.state = "CHECKPOINTED"
            job.save(jobs_dir / f"{doc_fp}.json")
            clips.append((clip, scene.duration_seconds))

        doc_audio = work_dir / f"audio_{document.documentary.duration_seconds}.wav"
        _write_wav(doc_audio, assets.generate_audio(document.documentary.duration_seconds))
        list_path = work_dir / f"{job_id}_doc.ffconcat"
        ffmpeg_module.write_concat_file(clips, list_path)
        for stale in exports_dir.glob(".*.tmp-*.mp4"):
            try:
                stale.unlink()
            except OSError:
                pass
        tmp_out = exports_dir / f".{final_doc.name}.tmp-{os.getpid()}.mp4"
        proc = ffmpeg_module.run(ffmpeg_module.mux_command(list_path, doc_audio, tmp_out), timeout=600)
        if proc.returncode != 0:
            raise RenderError(f"Documentary mux failed: {(proc.stderr or proc.stdout or '').strip()}")
        verify_module.verify_output(tmp_out, document.documentary.width, document.documentary.height, document.documentary.duration_seconds)
        os.replace(str(tmp_out), str(final_doc))

        short_source = storyboard.get_short_source(document)
        short_clip = _render_scene(job_id, short_source, document.short.width, document.short.height, work_dir, job, duration_override=document.short.duration_seconds)
        short_audio = work_dir / f"audio_{document.short.duration_seconds}.wav"
        _write_wav(short_audio, assets.generate_audio(document.short.duration_seconds))
        tmp_out_short = exports_dir / f".{final_short.name}.tmp-{os.getpid()}.mp4"
        proc = ffmpeg_module.run(ffmpeg_module.mux_direct_command(short_clip, short_audio, tmp_out_short), timeout=600)
        if proc.returncode != 0:
            raise RenderError(f"Short vertical mux failed: {(proc.stderr or proc.stdout or '').strip()}")
        verify_module.verify_output(tmp_out_short, document.short.width, document.short.height, document.short.duration_seconds)
        os.replace(str(tmp_out_short), str(final_short))

        job.state = "COMPLETED"
        job.error = None
        job.save(jobs_dir / f"{doc_fp}.json")
        return {
            "documentary": str(final_doc),
            "short": str(final_short),
            "skipped": False,
            "job_state": "COMPLETED",
        }
    except Exception as exc:  # noqa: BLE001
        job.state = "FAILED"
        job.error = str(exc)
        try:
            job.save(jobs_dir / f"{job.fingerprint}.json")
        except Exception:
            pass
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="e2mc", description="E2MC Stage 0 media render CLI.")
    parser.add_argument("document", help="Path to storyboard JSON document.")
    parser.add_argument("--output-dir", default=None, help="Output directory (default: <repo>/exports).")
    parser.add_argument("--tmp-dir", default=None, help="Temporary render directory (default: <repo>/tmp).")
    args = parser.parse_args(argv)

    source_path = args.document
    document = document_model.load_document(source_path)
    exports_dir = Path(args.output_dir) if args.output_dir else config.get_exports_dir()
    work_dir = Path(args.tmp_dir) if args.tmp_dir else config.get_work_dir()

    try:
        summary = render_document(source_path, document, work_dir, exports_dir)
    except E2MCError as exc:
        print(f"e2mc: error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"e2mc: internal error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(summary, indent=2))
    return 0
