from e2mc.errors import RenderError
from e2mc.render import ffmpeg as ffmpeg_module
from e2mc.render.ffmpeg import build_scene_video_command


def test_build_scene_video_command_contains_expected_args(tmp_path):
    out = tmp_path / "scene.mp4"
    cmd = build_scene_video_command(tmp_path / "img.png", out, 12.0, 1920, 1080, "Hello world")
    assert "ffmpeg" in cmd[0].lower()
    assert "-loop" in cmd
    assert str(tmp_path / "img.png") in cmd
    assert str(out) in cmd
    assert "-c:v" in cmd and "libx264" in cmd
    assert "-pix_fmt" in cmd and "yuv420p" in cmd


def test_run_raises_render_error_when_ffmpeg_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(ffmpeg_module, "get_ffmpeg", lambda: None)
    try:
        ffmpeg_module.run(["ffmpeg", "-version"])
        raise AssertionError("expected RenderError")
    except RenderError:
        pass
