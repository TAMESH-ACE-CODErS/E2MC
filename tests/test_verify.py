import shutil

import pytest

from e2mc.errors import VerifyError
from e2mc.verify import ffprobe as ffprobe_module


@pytest.mark.skipif(shutil.which("ffprobe") is None, reason="FFmpeg/ffprobe not installed")
def test_verify_output_missing_file_raises(tmp_path):
    with pytest.raises(VerifyError):
        ffprobe_module.verify_output(tmp_path / "missing.mp4", 1920, 1080)


@pytest.mark.skipif(shutil.which("ffprobe") is None, reason="FFmpeg/ffprobe not installed")
def test_decode_check_missing_file_raises(tmp_path):
    with pytest.raises(VerifyError):
        ffprobe_module.decode_check(tmp_path / "missing.mp4")
