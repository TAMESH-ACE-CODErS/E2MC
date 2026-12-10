import shutil

import pytest

from e2mc.errors import RenderError
from e2mc.render import ffmpeg as ffmpeg_module
from e2mc.render.ffmpeg import build_scene_video_command, subtitle_text_path
from e2mc.sources import assets
from e2mc.sources.document import ImageSpec, Scene

HOSTILE_SUBTITLES = [
    "It's a test.",
    "Time: 12:30",
    "100% done",
    "back\\slash",
    "line1\nline2",
    "Grüße 月球",
    "x':textfile=C\\Windows\\win.ini':y=0",
    "drawtext=text='injected'",
]


def test_build_scene_video_command_contains_expected_args(tmp_path):
    out = tmp_path / "scene.mp4"
    cmd = build_scene_video_command(tmp_path / "img.png", out, 12.0, 1920, 1080, "Hello world")
    assert "ffmpeg" in cmd[0].lower()
    assert "-loop" in cmd
    assert str(tmp_path / "img.png") in cmd
    assert str(out) in cmd
    assert "-c:v" in cmd and "libx264" in cmd
    assert "-pix_fmt" in cmd and "yuv420p" in cmd


@pytest.mark.parametrize("subtitle", HOSTILE_SUBTITLES)
def test_subtitle_content_goes_to_textfile(tmp_path, subtitle):
    out = tmp_path / "scene.mp4"
    cmd = build_scene_video_command(tmp_path / "img.png", out, 1.0, 320, 180, subtitle)
    vf = cmd[cmd.index("-vf") + 1]
    assert "textfile=" in vf
    assert "expansion=none" in vf
    assert "text='" not in vf
    assert subtitle not in " ".join(cmd)
    subtitle_file = subtitle_text_path(out)
    assert subtitle_file.read_text(encoding="utf-8") == subtitle
    # Drive-letter colon in the textfile path must be escaped for the filter parser.
    assert "\\:" in vf


def test_no_subtitle_no_textfile(tmp_path):
    out = tmp_path / "scene.mp4"
    cmd = build_scene_video_command(tmp_path / "img.png", out, 1.0, 320, 180, None)
    vf = cmd[cmd.index("-vf") + 1]
    assert "drawtext" not in vf
    assert not subtitle_text_path(out).exists()


def test_render_scene_rejects_unsafe_id_without_writing(tmp_path):
    from e2mc.cli import _render_scene

    scene = Scene(
        id="..\\..\\pwned",
        duration_seconds=1.0,
        image=ImageSpec.generated(32, 32, 1),
        subtitle=None,
    )
    with pytest.raises(RenderError):
        _render_scene("job", scene, 32, 32, tmp_path, job=None)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="FFmpeg/ffprobe not installed",
)
def test_hostile_subtitle_renders(tmp_path):
    img = tmp_path / "img.png"
    assets.generate_image(320, 180, seed=5).save(str(img))
    out = tmp_path / "clip.mp4"
    hostile = "It's 100%: x' \n second line \\ end"
    cmd = build_scene_video_command(img, out, 1.0, 320, 180, hostile)
    proc = ffmpeg_module.run(cmd, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert out.exists() and out.stat().st_size > 0
    subtitle_text_path(out).unlink(missing_ok=True)


def test_run_raises_render_error_when_ffmpeg_missing(monkeypatch):
    monkeypatch.setattr(ffmpeg_module, "get_ffmpeg", lambda: None)
    with pytest.raises(RenderError):
        ffmpeg_module.run(["ffmpeg", "-version"])


def test_binary_discovery_falls_back_to_static_ffmpeg(monkeypatch):
    state = {"added": False}

    def fake_which(name):
        if state["added"] and name in ("ffmpeg", "ffprobe"):
            return f"C:/tools/{name}.exe"
        return None

    def fake_add_paths(weak=False):
        state["added"] = True

    import static_ffmpeg

    monkeypatch.setattr(ffmpeg_module, "_paths_ready", False)
    monkeypatch.setattr(ffmpeg_module.shutil, "which", fake_which)
    monkeypatch.setattr(static_ffmpeg, "add_paths", fake_add_paths)
    assert ffmpeg_module.get_ffmpeg() == "C:/tools/ffmpeg.exe"
    assert ffmpeg_module.get_ffprobe() == "C:/tools/ffprobe.exe"


def test_binary_discovery_prefers_system_ffmpeg(monkeypatch):
    calls = []
    monkeypatch.setattr(ffmpeg_module, "_paths_ready", False)
    monkeypatch.setattr(
        ffmpeg_module.shutil,
        "which",
        lambda name: calls.append(name) or f"C:/system/{name}.exe",
    )
    import static_ffmpeg

    monkeypatch.setattr(static_ffmpeg, "add_paths", lambda weak=False: (_ for _ in ()).throw(AssertionError("must not be called")))
    assert ffmpeg_module.get_ffmpeg() == "C:/system/ffmpeg.exe"
    assert ffmpeg_module.get_ffprobe() == "C:/system/ffprobe.exe"
