"""Stage 6.4A: clip quality-control service and focused tests."""

import shutil
import subprocess

import pytest

from api.app.services import qc_service
from e2mc.render.ffmpeg import get_ffmpeg

S = "s=320x240:r=10"

BLACK_LINE = "[blackdetect @ 0x] black_start:0 black_end:2 black_duration:2"
FREEZE_LINES = (
    "[freezedetect @ 0x] lavfi.freezedetect.freeze_start: 0\n"
    "[freezedetect @ 0x] lavfi.freezedetect.freeze_duration: 4\n"
    "[freezedetect @ 0x] lavfi.freezedetect.freeze_end: 4"
)
SILENCE_LINES = (
    "[silencedetect @ 0x] silence_start: 0\n"
    "[silencedetect @ 0x] silence_end: 6.016 | silence_duration: 6.016"
)
VOLUME_LINES = (
    "[Parsed_volumedetect_0 @ 0x] n_samples: 96256\n"
    "[Parsed_volumedetect_0 @ 0x] mean_volume: -47.1 dB\n"
    "[Parsed_volumedetect_0 @ 0x] max_volume: -43.5 dB"
)


def _require_ffmpeg():
    if get_ffmpeg() is None:
        pytest.skip("FFmpeg not available")


def _gen(parts, path):
    cmd = [get_ffmpeg()] + parts + [str(path)]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stderr


def _gen_clean(path):
    _gen(
        [
            "-y",
            "-f", "lavfi", "-i", f"testsrc={S}:d=6",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=16000:d=6",
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        ],
        path,
    )


def _gen_black_mid(path):
    _gen(
        [
            "-y",
            "-f", "lavfi", "-i", f"color=c=black:{S}:d=2",
            "-f", "lavfi", "-i", f"testsrc={S}:d=4",
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v]",
            "-map", "[v]",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
        ],
        path,
    )


def _gen_frozen_mid(path):
    _gen(
        [
            "-y",
            "-f", "lavfi", "-i", f"color=c=blue:{S}:d=4",
            "-f", "lavfi", "-i", f"testsrc={S}:d=2",
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v]",
            "-map", "[v]",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
        ],
        path,
    )


def _gen_end_freeze(path):
    # 2 s of motion followed by 4 s of a still image: FFmpeg logs
    # freeze_start but no freeze_end because the freeze continues to EOF.
    _gen(
        [
            "-y",
            "-f", "lavfi", "-i", f"testsrc={S}:d=2",
            "-f", "lavfi", "-i", f"color=c=blue:{S}:d=4",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:d=6",
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1[v]",
            "-map", "[v]",
            "-map", "2:a",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-shortest",
        ],
        path,
    )


def _gen_end_silence(path):
    # 2 s of tone followed by 4 s of silence that runs to EOF.
    _gen(
        [
            "-y",
            "-f", "lavfi", "-i", f"testsrc={S}:d=6",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:d=2",
            "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono:d=4",
            "-filter_complex", "[1:a][2:a]concat=n=2:v=0:a=1[a]",
            "-map", "0:v:0",
            "-map", "[a]",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-shortest",
        ],
        path,
    )


def _gen_silence(path):
    _gen(
        [
            "-y",
            "-f", "lavfi", "-i", f"testsrc={S}:d=6",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=16000:d=6",
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-af", "volume=0",
        ],
        path,
    )


def _gen_quiet(path):
    _gen(
        [
            "-y",
            "-f", "lavfi", "-i", f"testsrc={S}:d=6",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=16000:d=6",
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-af", "volume=0.05",
        ],
        path,
    )


def _gen_hot(path):
    _gen(
        [
            "-y",
            "-f", "lavfi", "-i", f"testsrc={S}:d=6",
            "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=16000:d=6",
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-af", "volume=8",
        ],
        path,
    )


def _gen_noaudio(path):
    _gen(
        ["-y", "-f", "lavfi", "-i", f"testsrc={S}:d=6", "-c:v", "libx264", "-pix_fmt", "yuv420p"],
        path,
    )


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    _require_ffmpeg()
    out = tmp_path_factory.mktemp("qc-media")
    files = {}
    for name, gen in (
        ("clean", _gen_clean),
        ("black", _gen_black_mid),
        ("frozen", _gen_frozen_mid),
        ("end_freeze", _gen_end_freeze),
        ("end_silence", _gen_end_silence),
        ("silence", _gen_silence),
        ("quiet", _gen_quiet),
        ("hot", _gen_hot),
        ("noaudio", _gen_noaudio),
    ):
        path = out / f"{name}.mp4"
        gen(path)
        files[name] = path
    return files


# --- real media fixtures ------------------------------------------------------


def test_clean_video_passes(media):
    result = qc_service.analyze_clip(media["clean"])
    assert result["version"] == qc_service.QC_VERSION
    assert result["status"] == "pass"
    assert result["incomplete"] is False
    assert result["findings"] == []
    assert result["measured"]["has_audio"] is True
    audio = result["measured"]["audio"]
    assert audio["present"] is True
    assert audio["mean_db"] > qc_service.QUIET_MEAN_DB
    assert audio["peak_db"] < qc_service.HOT_PEAK_DB


def test_black_segments(media):
    result = qc_service.analyze_clip(media["black"])
    codes = [f["code"] for f in result["findings"]]
    assert qc_service.QC_BLACK_SEGMENT in codes
    assert result["status"] == "warn"
    segments = result["measured"]["black_segments"]
    assert len(segments) == 1
    assert segments[0]["duration_seconds"] >= qc_service.BLACK_MIN_SECONDS
    finding = next(f for f in result["findings"] if f["code"] == qc_service.QC_BLACK_SEGMENT)
    assert finding["start"] == segments[0]["start"]
    assert finding["end"] == segments[0]["end"]


def test_frozen_segments(media):
    result = qc_service.analyze_clip(media["frozen"])
    codes = [f["code"] for f in result["findings"]]
    assert qc_service.QC_FROZEN_SEGMENT in codes
    assert result["status"] == "warn"
    segments = result["measured"]["frozen_segments"]
    assert len(segments) == 1
    assert segments[0]["duration_seconds"] >= qc_service.FROZEN_MIN_SECONDS


def test_silence_audio(media):
    result = qc_service.analyze_clip(media["silence"])
    codes = [f["code"] for f in result["findings"]]
    assert qc_service.QC_SILENCE_SEGMENT in codes
    segments = result["measured"]["silence_segments"]
    assert len(segments) == 1
    assert segments[0]["duration_seconds"] >= qc_service.SILENCE_MIN_SECONDS


def test_quiet_audio(media):
    result = qc_service.analyze_clip(media["quiet"])
    codes = [f["code"] for f in result["findings"]]
    assert qc_service.QC_AUDIO_QUIET in codes
    assert qc_service.QC_SILENCE_SEGMENT not in codes
    mean = result["measured"]["audio"]["mean_db"]
    assert mean is not None
    assert qc_service.QUIET_MEAN_DB > mean >= qc_service.SILENCE_NOISE_DB


def test_hot_audio(media):
    result = qc_service.analyze_clip(media["hot"])
    codes = [f["code"] for f in result["findings"]]
    assert qc_service.QC_AUDIO_HOT in codes
    peak = result["measured"]["audio"]["peak_db"]
    assert peak is not None
    assert peak >= qc_service.HOT_PEAK_DB


def test_no_audio_is_informational(media):
    result = qc_service.analyze_clip(media["noaudio"])
    assert result["status"] == "pass"
    assert result["findings"] == []
    assert result["measured"]["has_audio"] is False
    assert result["measured"]["audio"]["present"] is False


# --- parser unit tests -------------------------------------------------------


def test_parse_empty_output():
    data = qc_service.parse_qc_output("")
    assert data["black_segments"] == []
    assert data["frozen_segments"] == []
    assert data["silence_segments"] == []
    assert data["audio"] == {"present": False, "mean_db": None, "peak_db": None}


def test_parse_unexpected_output():
    data = qc_service.parse_qc_output("random junk\n[blackdetect @ 0x] something else\n")
    assert data["black_segments"] == []
    assert data["audio"]["present"] is False


def test_parse_black_line():
    data = qc_service.parse_qc_output(BLACK_LINE)
    assert data["black_segments"] == [{"start": 0.0, "end": 2.0, "duration_seconds": 2.0}]


def test_parse_black_below_threshold():
    data = qc_service.parse_qc_output(
        "[blackdetect @ 0x] black_start:0 black_end:0.5 black_duration:0.5"
    )
    assert data["black_segments"] == []


def test_parse_freeze_sequence():
    data = qc_service.parse_qc_output(FREEZE_LINES)
    assert data["frozen_segments"] == [{"start": 0.0, "end": 4.0, "duration_seconds": 4.0}]


def test_parse_freeze_below_threshold():
    text = (
        "[freezedetect @ 0x] lavfi.freezedetect.freeze_start: 0\n"
        "[freezedetect @ 0x] lavfi.freezedetect.freeze_duration: 2\n"
        "[freezedetect @ 0x] lavfi.freezedetect.freeze_end: 2"
    )
    assert qc_service.parse_qc_output(text)["frozen_segments"] == []


def test_parse_silence_sequence():
    data = qc_service.parse_qc_output(SILENCE_LINES)
    assert data["silence_segments"] == [{"start": 0.0, "end": 6.016, "duration_seconds": 6.016}]


def test_parse_silence_below_threshold():
    text = (
        "[silencedetect @ 0x] silence_start: 0\n"
        "[silencedetect @ 0x] silence_end: 1.5 | silence_duration: 1.0"
    )
    assert qc_service.parse_qc_output(text)["silence_segments"] == []


def test_parse_volumedetect():
    data = qc_service.parse_qc_output(VOLUME_LINES)
    assert data["audio"] == {"present": True, "mean_db": -47.1, "peak_db": -43.5}


# --- controlled error paths ---------------------------------------------------


def test_missing_input_raises(tmp_path):
    with pytest.raises(qc_service.QcInputError):
        qc_service.analyze_clip(tmp_path / "nope.mp4")


def test_missing_ffmpeg(media, monkeypatch):
    monkeypatch.setattr(qc_service.ffmpeg_module, "get_ffmpeg", lambda: None)
    result = qc_service.analyze_clip(media["clean"])
    assert result["status"] == "incomplete"
    assert result["incomplete"] is True
    assert [f["code"] for f in result["findings"]] == [qc_service.QC_FFMPEG_MISSING]
    assert result["findings"][0]["severity"] == "error"


def test_spawn_failure(media, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("spawn failed")

    monkeypatch.setattr(qc_service.subprocess, "Popen", boom)
    result = qc_service.analyze_clip(media["clean"])
    assert result["status"] == "incomplete"
    assert [f["code"] for f in result["findings"]] == [qc_service.QC_SPAWN_FAILED]


def test_timeout(media):
    # Negative deadline is unambiguously in the past on the first poll.
    result = qc_service.analyze_clip(media["clean"], timeout_seconds=-1)
    assert result["status"] == "incomplete"
    assert [f["code"] for f in result["findings"]] == [qc_service.QC_TIMEOUT]


def test_nonzero_exit(media, monkeypatch):
    def fake_run(cmd, timeout_seconds):
        return {"error": "exit", "stderr": "boom\n", "returncode": 1}

    monkeypatch.setattr(qc_service, "_run_qc_pass", fake_run)
    result = qc_service.analyze_clip(media["clean"])
    assert result["status"] == "incomplete"
    assert [f["code"] for f in result["findings"]] == [qc_service.QC_NONZERO_EXIT]


def test_malformed_output(media, monkeypatch):
    def fake_run(cmd, timeout_seconds):
        return {"error": None, "stderr": "unexpected garbage\n", "returncode": 0}

    monkeypatch.setattr(qc_service, "_run_qc_pass", fake_run)
    # media["clean"] has audio per ffprobe, but the pass output has none.
    result = qc_service.analyze_clip(media["clean"])
    assert result["incomplete"] is True
    assert [f["code"] for f in result["findings"]] == [qc_service.QC_MALFORMED_OUTPUT]


def test_multiple_findings(media, monkeypatch):
    synthetic = "\n".join(
        [
            BLACK_LINE,
            *FREEZE_LINES.splitlines(),
            *SILENCE_LINES.splitlines(),
            *VOLUME_LINES.splitlines(),
        ]
    )

    def fake_run(cmd, timeout_seconds):
        return {"error": None, "stderr": synthetic, "returncode": 0}

    monkeypatch.setattr(qc_service, "_run_qc_pass", fake_run)
    result = qc_service.analyze_clip(media["clean"])
    codes = sorted(f["code"] for f in result["findings"])
    assert codes == sorted(
        [
            qc_service.QC_BLACK_SEGMENT,
            qc_service.QC_FROZEN_SEGMENT,
            qc_service.QC_SILENCE_SEGMENT,
            qc_service.QC_AUDIO_QUIET,
        ]
    )
    assert result["status"] == "warn"


# --- subprocess safety -------------------------------------------------------


class _FakeProc:
    def __init__(self, lines):
        self.stderr = iter(lines)
        self.returncode = 0

    def poll(self):
        return 0

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        pass

    def kill(self):
        pass


def test_bounded_stderr(monkeypatch):
    lines = [f"line {i}\n" for i in range(200)]

    def fake_popen(cmd, stdout=None, stderr=None, text=None):
        return _FakeProc(lines)

    monkeypatch.setattr(qc_service.subprocess, "Popen", fake_popen)
    run = qc_service._run_qc_pass(["ffmpeg", "-i", "x"], 5.0)
    assert run["error"] is None
    out_lines = run["stderr"].splitlines()
    assert len(out_lines) <= qc_service.STDERR_TAIL_LIMIT
    assert "line 199" in run["stderr"]


def test_no_temp_files_created(media, tmp_path):
    target = tmp_path / "clip.mp4"
    shutil.copy(media["clean"], target)
    before = set(p.name for p in tmp_path.iterdir())
    result = qc_service.analyze_clip(target)
    assert result["status"] == "pass"
    after = set(p.name for p in tmp_path.iterdir())
    assert after == before


# --- F1: detection-line retention despite bounded stderr tail ----------------


def test_detection_line_survives_stderr_tail(monkeypatch):
    lines = [BLACK_LINE] + [f"junk {i}" for i in range(60)]

    def fake_popen(cmd, stdout=None, stderr=None, text=None):
        return _FakeProc(lines)

    monkeypatch.setattr(qc_service.subprocess, "Popen", fake_popen)
    run = qc_service._run_qc_pass(["ffmpeg", "-i", "x"], 5.0)
    assert run["error"] is None
    assert any("black_start" in l for l in run["detection_lines"])
    data = qc_service.parse_qc_output("\n".join(run["detection_lines"]))
    assert len(data["black_segments"]) == 1
    # The diagnostic stderr tail remains bounded.
    assert len(run["stderr"].splitlines()) <= qc_service.STDERR_TAIL_LIMIT


def test_detection_lines_before_and_after_junk(monkeypatch):
    lines = [BLACK_LINE] + [f"junk {i}" for i in range(60)] + list(FREEZE_LINES.splitlines())

    def fake_popen(cmd, stdout=None, stderr=None, text=None):
        return _FakeProc(lines)

    monkeypatch.setattr(qc_service.subprocess, "Popen", fake_popen)
    run = qc_service._run_qc_pass(["ffmpeg", "-i", "x"], 5.0)
    assert run["error"] is None
    detection = run["detection_lines"]
    assert any("black_start" in l for l in detection)
    assert any("freeze_start" in l for l in detection)
    data = qc_service.parse_qc_output("\n".join(detection))
    assert len(data["black_segments"]) == 1
    assert len(data["frozen_segments"]) == 1


def test_detection_overflow(monkeypatch):
    lines = [BLACK_LINE] * 60

    def fake_popen(cmd, stdout=None, stderr=None, text=None):
        return _FakeProc(lines)

    monkeypatch.setattr(qc_service.subprocess, "Popen", fake_popen)
    run = qc_service._run_qc_pass(["ffmpeg", "-i", "x"], 5.0)
    assert run["error"] is None
    assert run["detection_overflow"] is True
    assert len(run["detection_lines"]) <= qc_service.DETECTION_TAIL_LIMIT


def test_detection_overflow_marks_incomplete(media, monkeypatch):
    def fake_run(cmd, timeout_seconds):
        return {
            "error": None,
            "stderr": "",
            "returncode": 0,
            "detection_lines": [],
            "detection_overflow": True,
        }

    monkeypatch.setattr(qc_service, "_run_qc_pass", fake_run)
    result = qc_service.analyze_clip(media["clean"])
    assert result["status"] == "incomplete"
    assert result["incomplete"] is True
    assert [f["code"] for f in result["findings"]] == [qc_service.QC_DETECTION_OVERFLOW]


# --- F2: incomplete freeze/silence event sequences --------------------------


FREEZE_START_LINE = "lavfi.freezedetect.freeze_start: 0"
FREEZE_NO_END = FREEZE_START_LINE + "\n" + "lavfi.freezedetect.freeze_duration: 4"


def test_freeze_start_without_end_is_incomplete():
    data = qc_service.parse_qc_output(FREEZE_NO_END)
    assert data["frozen_segments"] == []
    assert data["incomplete_events"]


def test_silence_start_without_end_is_incomplete():
    data = qc_service.parse_qc_output("silence_start: 0\n")
    assert data["silence_segments"] == []
    assert data["incomplete_events"]


def test_orphan_freeze_end_is_incomplete():
    data = qc_service.parse_qc_output("lavfi.freezedetect.freeze_end: 4\n")
    assert data["frozen_segments"] == []
    assert data["incomplete_events"]


def test_repeated_freeze_starts_is_incomplete():
    text = (
        "lavfi.freezedetect.freeze_start: 0\n"
        "lavfi.freezedetect.freeze_start: 10\n"
    )
    data = qc_service.parse_qc_output(text)
    assert data["frozen_segments"] == []
    assert data["incomplete_events"]


def test_valid_multiple_events_no_incomplete():
    text = "\n".join(FREEZE_LINES.splitlines()) + "\n" + "\n".join(FREEZE_LINES.splitlines())
    data = qc_service.parse_qc_output(text)
    assert len(data["frozen_segments"]) == 2
    assert data["incomplete_events"] == []


def test_mixed_valid_and_incomplete_events():
    text = "\n".join(FREEZE_LINES.splitlines()) + "\n" + FREEZE_START_LINE + "\n"
    data = qc_service.parse_qc_output(text)
    assert len(data["frozen_segments"]) == 1
    assert any("freeze_start without freeze_end" in e for e in data["incomplete_events"])


def test_incomplete_freeze_event_marks_result_incomplete(media, monkeypatch):
    # Unknown clip duration: EOF closure is not allowed, so the open
    # freeze event must stay incomplete.
    monkeypatch.setattr(qc_service, "_probe_streams", lambda path: (False, None))

    def fake_run(cmd, timeout_seconds):
        return {"error": None, "stderr": FREEZE_NO_END + "\n", "returncode": 0}

    monkeypatch.setattr(qc_service, "_run_qc_pass", fake_run)
    result = qc_service.analyze_clip(media["clean"])
    assert result["incomplete"] is True
    assert [f["code"] for f in result["findings"]] == [qc_service.QC_MALFORMED_OUTPUT]


# --- F3: incomplete audio measurements ---------------------------------------

VOLUME_N_ONLY = "[Parsed_volumedetect_0 @ 0x] n_samples: 96256"
VOLUME_MEAN_ONLY = VOLUME_N_ONLY + "\n[Parsed_volumedetect_0 @ 0x] mean_volume: -20.0 dB"
VOLUME_MAX_ONLY = VOLUME_N_ONLY + "\n[Parsed_volumedetect_0 @ 0x] max_volume: -43.5 dB"
VOLUME_BAD_MEAN = VOLUME_N_ONLY + "\n[Parsed_volumedetect_0 @ 0x] mean_volume: abc dB"
VOLUME_LINES_VALID = (
    "[Parsed_volumedetect_0 @ 0x] n_samples: 96256\n"
    "[Parsed_volumedetect_0 @ 0x] mean_volume: -20.0 dB\n"
    "[Parsed_volumedetect_0 @ 0x] max_volume: -15.0 dB"
)


def test_volumedetect_n_samples_only_has_missing_measurements():
    data = qc_service.parse_qc_output(VOLUME_N_ONLY + "\n")
    assert data["audio"]["present"] is True
    assert data["audio"]["mean_db"] is None
    assert data["audio"]["peak_db"] is None


def test_volumedetect_n_samples_only_incomplete(media, monkeypatch):
    monkeypatch.setattr(qc_service, "_probe_streams", lambda path: (True, 6.0))

    def fake_run(cmd, timeout_seconds):
        return {"error": None, "stderr": VOLUME_N_ONLY + "\n", "returncode": 0}

    monkeypatch.setattr(qc_service, "_run_qc_pass", fake_run)
    result = qc_service.analyze_clip(media["clean"])
    assert result["incomplete"] is True
    assert [f["code"] for f in result["findings"]] == [qc_service.QC_MALFORMED_OUTPUT]


def test_mean_without_peak_is_incomplete(media, monkeypatch):
    monkeypatch.setattr(qc_service, "_probe_streams", lambda path: (True, 6.0))

    def fake_run(cmd, timeout_seconds):
        return {"error": None, "stderr": VOLUME_MEAN_ONLY + "\n", "returncode": 0}

    monkeypatch.setattr(qc_service, "_run_qc_pass", fake_run)
    result = qc_service.analyze_clip(media["clean"])
    assert result["incomplete"] is True
    assert [f["code"] for f in result["findings"]] == [qc_service.QC_MALFORMED_OUTPUT]


def test_peak_without_mean_is_incomplete(media, monkeypatch):
    monkeypatch.setattr(qc_service, "_probe_streams", lambda path: (True, 6.0))

    def fake_run(cmd, timeout_seconds):
        return {"error": None, "stderr": VOLUME_MAX_ONLY + "\n", "returncode": 0}

    monkeypatch.setattr(qc_service, "_run_qc_pass", fake_run)
    result = qc_service.analyze_clip(media["clean"])
    assert result["incomplete"] is True
    assert [f["code"] for f in result["findings"]] == [qc_service.QC_MALFORMED_OUTPUT]


def test_malformed_mean_is_incomplete(media, monkeypatch):
    monkeypatch.setattr(qc_service, "_probe_streams", lambda path: (True, 6.0))

    def fake_run(cmd, timeout_seconds):
        return {"error": None, "stderr": VOLUME_BAD_MEAN + "\n", "returncode": 0}

    monkeypatch.setattr(qc_service, "_run_qc_pass", fake_run)
    result = qc_service.analyze_clip(media["clean"])
    assert result["incomplete"] is True
    assert [f["code"] for f in result["findings"]] == [qc_service.QC_MALFORMED_OUTPUT]


def test_valid_complete_volumedetect_is_valid(media, monkeypatch):
    monkeypatch.setattr(qc_service, "_probe_streams", lambda path: (True, 6.0))

    def fake_run(cmd, timeout_seconds):
        return {"error": None, "stderr": VOLUME_LINES_VALID + "\n", "returncode": 0}

    monkeypatch.setattr(qc_service, "_run_qc_pass", fake_run)
    result = qc_service.analyze_clip(media["clean"])
    assert result["incomplete"] is False
    assert result["status"] == "pass"
    assert [f["code"] for f in result["findings"]] == []


def test_confirmed_no_audio_with_no_volumedetect(media, monkeypatch):
    monkeypatch.setattr(qc_service, "_probe_streams", lambda path: (False, 6.0))

    def fake_run(cmd, timeout_seconds):
        return {"error": None, "stderr": "some unrelated log line\n", "returncode": 0}

    monkeypatch.setattr(qc_service, "_run_qc_pass", fake_run)
    result = qc_service.analyze_clip(media["clean"])
    assert result["status"] == "pass"
    assert result["incomplete"] is False
    assert [f["code"] for f in result["findings"]] == []


def test_repeated_volumedetect_blocks_last_wins(media, monkeypatch):
    monkeypatch.setattr(qc_service, "_probe_streams", lambda path: (True, 6.0))

    def fake_run(cmd, timeout_seconds):
        return {"error": None, "stderr": "\n".join(VOLUME_LINES.splitlines()) + "\n" + "\n".join(VOLUME_LINES.splitlines()) + "\n", "returncode": 0}

    monkeypatch.setattr(qc_service, "_run_qc_pass", fake_run)
    result = qc_service.analyze_clip(media["clean"])
    assert result["incomplete"] is False
    audio = result["measured"]["audio"]
    assert audio["present"] is True
    assert audio["mean_db"] == -47.1
    assert audio["peak_db"] == -43.5


# --- F4: timestamp ordering for freeze/silence ---------------------------------


def test_freeze_end_not_after_start():
    text = (
        "lavfi.freezedetect.freeze_start: 5\n"
        "lavfi.freezedetect.freeze_duration: 4\n"
        "lavfi.freezedetect.freeze_end: 2\n"
    )
    data = qc_service.parse_qc_output(text)
    assert data["frozen_segments"] == []
    assert any("freeze end not after start" in e for e in data["incomplete_events"])


def test_freeze_end_equal_start():
    text = (
        "lavfi.freezedetect.freeze_start: 2\n"
        "lavfi.freezedetect.freeze_duration: 0\n"
        "lavfi.freezedetect.freeze_end: 2\n"
    )
    data = qc_service.parse_qc_output(text)
    assert data["frozen_segments"] == []
    assert any("freeze end not after start" in e for e in data["incomplete_events"])


def test_freeze_negative_start():
    data = qc_service.parse_qc_output("lavfi.freezedetect.freeze_start: -1\n")
    assert data["frozen_segments"] == []
    assert data["incomplete_events"]


def test_freeze_nonfinite_start():
    data = qc_service.parse_qc_output("lavfi.freezedetect.freeze_start: nan\n")
    assert data["frozen_segments"] == []
    assert data["incomplete_events"]


def test_freeze_without_duration_derives_from_end_minus_start():
    text = "lavfi.freezedetect.freeze_start: 0\nlavfi.freezedetect.freeze_end: 4\n"
    data = qc_service.parse_qc_output(text)
    assert data["frozen_segments"] == [{"start": 0.0, "end": 4.0, "duration_seconds": 4.0}]
    assert data["incomplete_events"] == []


def test_silence_end_not_after_start():
    text = "silence_start: 5\nsilence_end: 2 | silence_duration: 2\n"
    data = qc_service.parse_qc_output(text)
    assert data["silence_segments"] == []
    assert any("silence end not after start" in e for e in data["incomplete_events"])


def test_silence_end_equal_start():
    text = "silence_start: 2\nsilence_end: 2 | silence_duration: 0\n"
    data = qc_service.parse_qc_output(text)
    assert data["silence_segments"] == []
    assert any("silence end not after start" in e for e in data["incomplete_events"])


# --- Stage 6.4A-E: EOF-terminated freeze/silence events ----------------------

EOF_DURATION = 6.0


def test_parse_freeze_eof_closes_at_clip_duration():
    data = qc_service.parse_qc_output(
        "lavfi.freezedetect.freeze_start: 2\n", clip_duration=EOF_DURATION
    )
    assert data["frozen_segments"] == [
        {"start": 2.0, "end": 6.0, "duration_seconds": 4.0}
    ]
    assert data["incomplete_events"] == []


def test_parse_silence_eof_closes_at_clip_duration():
    data = qc_service.parse_qc_output("silence_start: 2\n", clip_duration=EOF_DURATION)
    assert data["silence_segments"] == [
        {"start": 2.0, "end": 6.0, "duration_seconds": 4.0}
    ]
    assert data["incomplete_events"] == []


def test_parse_freeze_eof_below_threshold_is_not_reported():
    # 2 s of freeze is below FROZEN_MIN_SECONDS: closed, but not a finding.
    data = qc_service.parse_qc_output(
        "lavfi.freezedetect.freeze_start: 4\n", clip_duration=EOF_DURATION
    )
    assert data["frozen_segments"] == []
    assert data["incomplete_events"] == []


def test_parse_silence_eof_below_threshold_is_not_reported():
    # 1 s of silence is below SILENCE_MIN_SECONDS: closed, but not a finding.
    data = qc_service.parse_qc_output("silence_start: 5\n", clip_duration=EOF_DURATION)
    assert data["silence_segments"] == []
    assert data["incomplete_events"] == []


def test_parse_freeze_eof_exactly_at_threshold():
    data = qc_service.parse_qc_output(
        "lavfi.freezedetect.freeze_start: 3\n", clip_duration=EOF_DURATION
    )
    assert data["frozen_segments"] == [
        {"start": 3.0, "end": 6.0, "duration_seconds": 3.0}
    ]
    assert data["incomplete_events"] == []


def test_parse_silence_eof_exactly_at_threshold():
    data = qc_service.parse_qc_output("silence_start: 4\n", clip_duration=EOF_DURATION)
    assert data["silence_segments"] == [
        {"start": 4.0, "end": 6.0, "duration_seconds": 2.0}
    ]
    assert data["incomplete_events"] == []


@pytest.mark.parametrize("start", [EOF_DURATION, EOF_DURATION + 1.0])
def test_parse_eof_start_at_or_beyond_duration_is_incomplete(start):
    data = qc_service.parse_qc_output(
        f"lavfi.freezedetect.freeze_start: {start}\n", clip_duration=EOF_DURATION
    )
    assert data["frozen_segments"] == []
    assert any("freeze_start without freeze_end" in e for e in data["incomplete_events"])


@pytest.mark.parametrize("duration", [None, 0.0, -1.0, float("nan"), float("inf")])
def test_parse_eof_without_usable_duration_stays_incomplete(duration):
    data = qc_service.parse_qc_output(
        "lavfi.freezedetect.freeze_start: 0\n", clip_duration=duration
    )
    assert data["frozen_segments"] == []
    assert any("freeze_start without freeze_end" in e for e in data["incomplete_events"])


def test_parse_silence_eof_without_usable_duration_stays_incomplete():
    data = qc_service.parse_qc_output("silence_start: 0\n")
    assert data["silence_segments"] == []
    assert any("silence_start without silence_end" in e for e in data["incomplete_events"])


def test_parse_eof_events_never_extend_beyond_clip_duration():
    text = "lavfi.freezedetect.freeze_start: 1\nsilence_start: 0.5\n"
    data = qc_service.parse_qc_output(text, clip_duration=EOF_DURATION)
    assert data["incomplete_events"] == []
    segments = data["frozen_segments"] + data["silence_segments"]
    assert len(segments) == 2
    for segment in segments:
        assert segment["start"] < segment["end"] <= EOF_DURATION


def test_parse_eof_does_not_alter_mid_clip_events():
    text = "\n".join(FREEZE_LINES.splitlines()) + "\n" + "\n".join(
        SILENCE_LINES.splitlines()
    )
    data = qc_service.parse_qc_output(text, clip_duration=6.1)
    assert data["frozen_segments"] == [
        {"start": 0.0, "end": 4.0, "duration_seconds": 4.0}
    ]
    assert data["silence_segments"] == [
        {"start": 0.0, "end": 6.016, "duration_seconds": 6.016}
    ]
    assert data["incomplete_events"] == []


def test_parse_eof_repeated_starts_remain_incomplete():
    text = "lavfi.freezedetect.freeze_start: 1\nlavfi.freezedetect.freeze_start: 2\n"
    data = qc_service.parse_qc_output(text, clip_duration=EOF_DURATION)
    assert data["frozen_segments"] == [
        {"start": 2.0, "end": 6.0, "duration_seconds": 4.0}
    ]
    assert any("freeze_start without freeze_end" in e for e in data["incomplete_events"])


def test_parse_eof_orphan_end_remains_incomplete():
    data = qc_service.parse_qc_output(
        "lavfi.freezedetect.freeze_end: 4\n", clip_duration=EOF_DURATION
    )
    assert data["frozen_segments"] == []
    assert any("freeze_end without freeze_start" in e for e in data["incomplete_events"])


def test_parse_eof_is_deterministic():
    text = "lavfi.freezedetect.freeze_start: 2\nsilence_start: 3\n"
    first = qc_service.parse_qc_output(text, clip_duration=EOF_DURATION)
    second = qc_service.parse_qc_output(text, clip_duration=EOF_DURATION)
    assert first == second


def _analyze_with(monkeypatch, media, *, has_audio, duration, stderr):
    monkeypatch.setattr(
        qc_service, "_probe_streams", lambda path: (has_audio, duration)
    )

    def fake_run(cmd, timeout_seconds):
        return {"error": None, "stderr": stderr, "returncode": 0}

    monkeypatch.setattr(qc_service, "_run_qc_pass", fake_run)
    return qc_service.analyze_clip(media["clean"])


def test_analyze_eof_freeze_is_not_malformed(media, monkeypatch):
    result = _analyze_with(
        monkeypatch,
        media,
        has_audio=False,
        duration=6.0,
        stderr="lavfi.freezedetect.freeze_start: 2\n",
    )
    assert result["incomplete"] is False
    assert result["status"] == "warn"
    assert [f["code"] for f in result["findings"]] == [qc_service.QC_FROZEN_SEGMENT]
    assert result["measured"]["frozen_segments"] == [
        {"start": 2.0, "end": 6.0, "duration_seconds": 4.0}
    ]


def test_analyze_eof_silence_is_not_malformed(media, monkeypatch):
    result = _analyze_with(
        monkeypatch,
        media,
        has_audio=True,
        duration=6.0,
        stderr="silence_start: 2\n" + "\n".join(VOLUME_LINES_VALID.splitlines()) + "\n",
    )
    assert result["incomplete"] is False
    assert result["status"] == "warn"
    codes = [f["code"] for f in result["findings"]]
    assert codes == [qc_service.QC_SILENCE_SEGMENT]
    assert result["measured"]["silence_segments"] == [
        {"start": 2.0, "end": 6.0, "duration_seconds": 4.0}
    ]


def test_analyze_eof_without_duration_stays_incomplete(media, monkeypatch):
    result = _analyze_with(
        monkeypatch,
        media,
        has_audio=False,
        duration=None,
        stderr="lavfi.freezedetect.freeze_start: 2\n",
    )
    assert result["incomplete"] is True
    assert result["status"] == "incomplete"
    assert [f["code"] for f in result["findings"]] == [qc_service.QC_MALFORMED_OUTPUT]
    assert result["measured"]["frozen_segments"] == []


def test_analyze_eof_start_at_duration_stays_incomplete(media, monkeypatch):
    result = _analyze_with(
        monkeypatch,
        media,
        has_audio=False,
        duration=6.0,
        stderr="lavfi.freezedetect.freeze_start: 6\n",
    )
    assert result["incomplete"] is True
    assert [f["code"] for f in result["findings"]] == [qc_service.QC_MALFORMED_OUTPUT]
    assert result["measured"]["frozen_segments"] == []


def test_eof_freeze_real_media(media):
    result = qc_service.analyze_clip(media["end_freeze"])
    codes = [f["code"] for f in result["findings"]]
    assert result["incomplete"] is False
    assert qc_service.QC_MALFORMED_OUTPUT not in codes
    assert qc_service.QC_FROZEN_SEGMENT in codes
    duration = result["measured"]["duration_seconds"]
    assert duration is not None and duration > 0
    segments = result["measured"]["frozen_segments"]
    assert len(segments) == 1
    segment = segments[0]
    assert segment["start"] == pytest.approx(2.0, abs=0.1)
    assert segment["end"] == pytest.approx(duration, abs=0.01)
    assert segment["duration_seconds"] >= qc_service.FROZEN_MIN_SECONDS


def test_eof_silence_real_media(media):
    result = qc_service.analyze_clip(media["end_silence"])
    codes = [f["code"] for f in result["findings"]]
    assert result["incomplete"] is False
    assert qc_service.QC_MALFORMED_OUTPUT not in codes
    assert qc_service.QC_SILENCE_SEGMENT in codes
    duration = result["measured"]["duration_seconds"]
    assert duration is not None and duration > 0
    segments = result["measured"]["silence_segments"]
    assert len(segments) == 1
    segment = segments[0]
    assert segment["start"] == pytest.approx(2.0, abs=0.1)
    assert segment["end"] == pytest.approx(duration, abs=0.05)
    assert segment["duration_seconds"] >= qc_service.SILENCE_MIN_SECONDS
