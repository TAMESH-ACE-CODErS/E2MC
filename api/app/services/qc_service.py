"""Stage 6.4A: standalone clip quality control (advisory findings).

QC inspects a finished clip with a single FFmpeg pass that runs the
blackdetect / freezedetect / silencedetect / volumedetect filters and
turns the filter log into structured, stable findings. QC is advisory:
it never rejects a clip or blocks completion; the Stage 6.3 strict
integrity verification remains the only completion gate.
"""

import logging
import math
import re
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Optional

from e2mc.render import ffmpeg as ffmpeg_module
from e2mc.verify.ffprobe import probe as ffprobe_probe

logger = logging.getLogger("e2mc.qc")

QC_VERSION = "1.0"

# Engineering defaults (Stage 6.4A thresholds). These are the single
# place to adjust QC behaviour; the parsers and the FFmpeg filter
# arguments are derived from them.
BLACK_MIN_SECONDS = 1.0
FROZEN_MIN_SECONDS = 3.0
SILENCE_MIN_SECONDS = 2.0
SILENCE_NOISE_DB = -50.0
QUIET_MEAN_DB = -45.0
HOT_PEAK_DB = -1.0

DEFAULT_TIMEOUT_SECONDS = 120.0
STDERR_TAIL_LIMIT = 50
DETECTION_TAIL_LIMIT = 50

QC_BLACK_SEGMENT = "black_segment"
QC_FROZEN_SEGMENT = "frozen_segment"
QC_SILENCE_SEGMENT = "silence_segment"
QC_AUDIO_QUIET = "audio_quiet"
QC_AUDIO_HOT = "audio_hot"
QC_FFMPEG_MISSING = "qc_ffmpeg_missing"
QC_SPAWN_FAILED = "qc_spawn_failed"
QC_TIMEOUT = "qc_timeout"
QC_NONZERO_EXIT = "qc_nonzero_exit"
QC_MALFORMED_OUTPUT = "qc_malformed_output"
QC_DETECTION_OVERFLOW = "qc_detection_overflow"

_SEGMENT_HUMAN = {
    QC_BLACK_SEGMENT: "Black segment",
    QC_FROZEN_SEGMENT: "Frozen segment",
    QC_SILENCE_SEGMENT: "Silence segment",
}

# blackdetect log line, e.g.:
#   [blackdetect @ 0x...] black_start:0 black_end:5.9 black_duration:5.9
_BLACK_RE = re.compile(r"black_start:([0-9.]+) black_end:([0-9.]+) black_duration:([0-9.]+)")
_FREEZE_START_RE = re.compile(r"lavfi\.freezedetect\.freeze_start:\s*([0-9.]+)")
_FREEZE_DURATION_RE = re.compile(r"lavfi\.freezedetect\.freeze_duration:\s*([0-9.]+)")
_FREEZE_END_RE = re.compile(r"lavfi\.freezedetect\.freeze_end:\s*([0-9.]+)")
_SILENCE_START_RE = re.compile(r"silence_start:\s*([0-9.]+)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*([0-9.]+)\s*\|\s*silence_duration:\s*([0-9.]+)")
_VOL_MEAN_RE = re.compile(r"mean_volume:\s*(-?[0-9.]+)\s*dB")
_VOL_MAX_RE = re.compile(r"max_volume:\s*(-?[0-9.]+)\s*dB")

# Lines containing any of these markers are "detection" lines: they carry
# blackdetect / freezedetect / silencedetect / volumedetect evidence and
# must survive even when the diagnostic stderr tail is truncated.
_DETECTION_MARKERS = (
    "black_start:",
    "black_end:",
    "black_duration:",
    "lavfi.freezedetect.freeze_start:",
    "lavfi.freezedetect.freeze_duration:",
    "lavfi.freezedetect.freeze_end:",
    "silence_start:",
    "silence_end:",
    "Parsed_volumedetect",
    "n_samples:",
    "mean_volume:",
    "max_volume:",
)


def _is_detection_line(line: str) -> bool:
    """Return True when the line carries QC detection evidence."""
    return any(marker in line for marker in _DETECTION_MARKERS)


class QcInputError(Exception):
    """Controlled input error (client-safe message)."""


# --- subprocess driver ------------------------------------------------------


def _terminate_process(proc: subprocess.Popen) -> None:
    """Terminate -> kill -> reap, mirroring the Stage 6.3 pattern."""
    try:
        proc.terminate()
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def _run_qc_pass(cmd, timeout_seconds: float) -> dict:
    """Run the QC FFmpeg pass with bounded stderr and reliable cleanup.

    Returns a dict with keys ``error`` (None, "spawn", "timeout" or
    "exit"), ``stderr`` (bounded tail text), ``returncode``,
    ``detection_lines`` (retained QC detection-marker lines) and
    ``detection_overflow`` (True when more detection lines were seen
    than ``DETECTION_TAIL_LIMIT``).
    """
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
    except OSError:
        return {
            "error": "spawn",
            "stderr": "",
            "returncode": None,
            "detection_lines": [],
            "detection_overflow": False,
        }

    tail: deque = deque(maxlen=STDERR_TAIL_LIMIT)
    detection_lines: deque = deque(maxlen=DETECTION_TAIL_LIMIT)
    detection_count = 0

    def drain() -> None:
        nonlocal detection_count
        assert proc.stderr is not None
        for line in proc.stderr:
            stripped = line.rstrip()
            tail.append(stripped)
            if _is_detection_line(stripped):
                detection_count += 1
                detection_lines.append(stripped)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout_seconds
    timed_out = False
    while proc.poll() is None:
        if time.monotonic() > deadline:
            timed_out = True
            _terminate_process(proc)
            break
        time.sleep(0.1)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
    reader.join(timeout=5)
    stderr_text = "\n".join(tail)
    if timed_out:
        result = {"error": "timeout", "stderr": stderr_text, "returncode": None}
    elif proc.returncode != 0:
        result = {"error": "exit", "stderr": stderr_text, "returncode": proc.returncode}
    else:
        result = {"error": None, "stderr": stderr_text, "returncode": proc.returncode}
    result["detection_lines"] = list(detection_lines)
    result["detection_overflow"] = detection_count > DETECTION_TAIL_LIMIT
    return result


# --- FFmpeg filter arguments ------------------------------------------------


def _format_number(value: float) -> str:
    text = f"{value:.1f}".rstrip("0").rstrip(".")
    return text or "0"


def _qc_filter_args() -> tuple[str, str]:
    vf = (
        f"blackdetect=d={_format_number(BLACK_MIN_SECONDS)}:pix_th=0.10,"
        f"freezedetect=n=0.003:d={_format_number(FROZEN_MIN_SECONDS)}"
    )
    af = (
        f"silencedetect=noise={_format_number(SILENCE_NOISE_DB)}dB:d={_format_number(SILENCE_MIN_SECONDS)},"
        f"volumedetect"
    )
    return vf, af


# --- parsers (pure; never raise on empty/unexpected output) ---------------


def _is_usable_duration(value) -> bool:
    """Return True when ``value`` is a finite, positive clip duration."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and value > 0


def _close_event_at_eof(
    start: float, clip_duration, min_seconds: float
) -> tuple[bool, Optional[dict]]:
    """Close an open freeze/silence event at clip EOF.

    FFmpeg does not emit ``freeze_end``/``freeze_duration`` when the clip
    ends while the video is still frozen, and some builds may omit
    ``silence_end`` at EOF as well. The independently measured clip
    duration is the authoritative upper bound, so an open event with a
    valid in-clip start is closed at EOF and then judged by the normal
    threshold instead of being reported as malformed.

    Returns ``(closed, segment)``. ``closed`` is False when the event
    cannot be closed from evidence (unknown or invalid clip duration, or
    a start that is not a valid timestamp strictly inside the clip); the
    caller must keep the conservative incomplete behaviour. When
    ``closed`` is True and ``segment`` is None the interval is shorter
    than ``min_seconds`` and is intentionally not reported.
    """
    if not _is_usable_duration(clip_duration):
        return False, None
    if not math.isfinite(start) or start < 0 or start >= clip_duration:
        return False, None
    duration = clip_duration - start
    if duration <= 0:
        return False, None
    if duration < min_seconds:
        return True, None
    return True, {
        "start": round(start, 3),
        "end": round(clip_duration, 3),
        "duration_seconds": round(duration, 3),
    }


def parse_qc_output(stderr_text: str, clip_duration: Optional[float] = None) -> dict:
    """Parse FFmpeg filter log lines into structured measurements.

    The returned dict also contains ``incomplete_events``: a list of
    human-readable descriptions of malformed event sequences (for
    example a freeze_start without freeze_end, an orphan
    freeze_end, an end timestamp that is not after the start, or an
    unparseable timestamp). Such sequences must not be silently
    dropped.

    ``clip_duration`` is the independently probed clip duration. When it
    is finite and positive, a freeze/silence event still open at the end
    of the log is treated as continuing to EOF and closed at
    ``clip_duration`` (subject to the normal thresholds), provided its
    start is a valid timestamp strictly inside the clip. Without a usable
    duration, open events remain incomplete.
    """
    data = {
        "black_segments": [],
        "frozen_segments": [],
        "silence_segments": [],
        "audio": {"present": False, "mean_db": None, "peak_db": None},
        "incomplete_events": [],
    }
    if not stderr_text:
        return data
    lines = stderr_text.splitlines()

    # blackdetect: "black_start:0 black_end:5.9 black_duration:5.9"
    for match in _BLACK_RE.finditer(stderr_text):
        try:
            start = float(match.group(1))
            end = float(match.group(2))
            duration = float(match.group(3))
        except ValueError:
            continue
        if duration >= BLACK_MIN_SECONDS and end > start:
            data["black_segments"].append(
                {"start": round(start, 3), "end": round(end, 3), "duration_seconds": round(duration, 3)}
            )

    # freezedetect: freeze_start / freeze_duration / freeze_end lines.
    open_start: Optional[float] = None
    open_duration: Optional[float] = None
    for line in lines:
        if "lavfi.freezedetect.freeze_start:" in line:
            if open_start is not None:
                data["incomplete_events"].append("freeze_start without freeze_end")
            match = _FREEZE_START_RE.search(line)
            if match:
                try:
                    open_start = float(match.group(1))
                    open_duration = None
                except ValueError:
                    data["incomplete_events"].append("unparseable freeze_start")
                    open_start = None
            else:
                data["incomplete_events"].append("unparseable freeze_start")
        elif "lavfi.freezedetect.freeze_duration:" in line:
            if open_start is not None:
                match = _FREEZE_DURATION_RE.search(line)
                if match:
                    try:
                        open_duration = float(match.group(1))
                    except ValueError:
                        data["incomplete_events"].append("unparseable freeze_duration")
                else:
                    data["incomplete_events"].append("unparseable freeze_duration")
        elif "lavfi.freezedetect.freeze_end:" in line:
            if open_start is None:
                data["incomplete_events"].append("freeze_end without freeze_start")
            else:
                match = _FREEZE_END_RE.search(line)
                if not match:
                    data["incomplete_events"].append("unparseable freeze_end")
                else:
                    try:
                        end = float(match.group(1))
                    except ValueError:
                        data["incomplete_events"].append("unparseable freeze_end")
                    else:
                        if end > open_start:
                            duration = (
                                open_duration
                                if open_duration is not None
                                else max(0.0, end - open_start)
                            )
                            if duration >= FROZEN_MIN_SECONDS:
                                data["frozen_segments"].append(
                                    {"start": round(open_start, 3), "end": round(end, 3), "duration_seconds": round(duration, 3)}
                                )
                        else:
                            data["incomplete_events"].append("freeze end not after start")
                        open_start = None
                        open_duration = None
    if open_start is not None:
        closed, segment = _close_event_at_eof(
            open_start, clip_duration, FROZEN_MIN_SECONDS
        )
        if not closed:
            data["incomplete_events"].append("freeze_start without freeze_end")
        elif segment is not None:
            data["frozen_segments"].append(segment)

    # silencedetect: "silence_start: 0" and "silence_end: 6.016 | silence_duration: 6.016"
    pending_start: Optional[float] = None
    for line in lines:
        if "silence_start:" in line:
            if pending_start is not None:
                data["incomplete_events"].append("silence_start without silence_end")
            match = _SILENCE_START_RE.search(line)
            if match:
                try:
                    pending_start = float(match.group(1))
                except ValueError:
                    data["incomplete_events"].append("unparseable silence_start")
                    pending_start = None
            else:
                data["incomplete_events"].append("unparseable silence_start")
                pending_start = None
        elif "silence_end:" in line:
            if pending_start is None:
                data["incomplete_events"].append("silence_end without silence_start")
            else:
                match = _SILENCE_END_RE.search(line)
                if not match:
                    data["incomplete_events"].append("unparseable silence_end")
                else:
                    try:
                        end = float(match.group(1))
                        duration = float(match.group(2))
                    except ValueError:
                        data["incomplete_events"].append("unparseable silence_end")
                    else:
                        if end > pending_start and duration >= SILENCE_MIN_SECONDS:
                            data["silence_segments"].append(
                                {"start": round(pending_start, 3), "end": round(end, 3), "duration_seconds": round(duration, 3)}
                            )
                        elif end <= pending_start:
                            data["incomplete_events"].append("silence end not after start")
                pending_start = None
    if pending_start is not None:
        closed, segment = _close_event_at_eof(
            pending_start, clip_duration, SILENCE_MIN_SECONDS
        )
        if not closed:
            data["incomplete_events"].append("silence_start without silence_end")
        elif segment is not None:
            data["silence_segments"].append(segment)

    # volumedetect: "n_samples: N", "mean_volume: X dB", "max_volume: Y dB"
    has_volumedetect = any(
        "Parsed_volumedetect" in line or "n_samples:" in line for line in lines
    )
    if has_volumedetect:
        data["audio"]["present"] = True
        for line in lines:
            match = _VOL_MEAN_RE.search(line)
            if match:
                try:
                    data["audio"]["mean_db"] = float(match.group(1))
                except ValueError:
                    pass
            match = _VOL_MAX_RE.search(line)
            if match:
                try:
                    data["audio"]["peak_db"] = float(match.group(1))
                except ValueError:
                    pass

    return data


# --- result assembly -------------------------------------------------------


def _base_result() -> dict:
    return {
        "version": QC_VERSION,
        "status": "pass",
        "incomplete": False,
        "findings": [],
        "measured": {
            "duration_seconds": None,
            "has_audio": False,
            "audio": {"present": False, "mean_db": None, "peak_db": None},
            "black_segments": [],
            "frozen_segments": [],
            "silence_segments": [],
        },
    }


def _finding(code: str, severity: str, message: str, start=None, end=None) -> dict:
    return {"code": code, "severity": severity, "message": message, "start": start, "end": end}


def _finalize(result: dict) -> dict:
    if result["incomplete"]:
        result["status"] = "incomplete"
    elif any(f.get("severity") == "warn" for f in result["findings"]):
        result["status"] = "warn"
    else:
        result["status"] = "pass"
    return result


def _error_result(code: str, message: str) -> dict:
    result = _base_result()
    result["incomplete"] = True
    result["findings"].append(_finding(code, "error", message))
    return _finalize(result)


def _segment_finding(code: str, segment: dict) -> dict:
    return _finding(
        code,
        "warn",
        "{} detected: start={:.3f}s end={:.3f}s duration={:.3f}s".format(
            _SEGMENT_HUMAN[code],
            segment["start"],
            segment["end"],
            segment["duration_seconds"],
        ),
        start=segment["start"],
        end=segment["end"],
    )


# --- stream probing ----------------------------------------------------------


def _probe_streams(path: Path):
    """Return (has_audio, duration_seconds); either may be None."""
    try:
        info = ffprobe_probe(path)
    except Exception:
        return None, None
    streams = info.get("streams") or []
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    duration = None
    fmt = info.get("format") or {}
    candidates = [fmt.get("duration")]
    for stream in streams:
        if stream.get("codec_type") in ("video", "audio"):
            candidates.append(stream.get("duration"))
    for value in candidates:
        try:
            if value is not None and float(value) > 0:
                duration = float(value)
                break
        except (TypeError, ValueError):
            continue
    return has_audio, duration


# --- public API ---------------------------------------------------------------


def analyze_clip(
    path,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ffmpeg_getter=None,
) -> dict:
    """Analyze one clip and return an advisory QC report.

    The result contains the QC version, status (pass/warn/incomplete),
    stable finding codes with severity, human-readable messages, start
    and end timestamps where applicable, measured values and the
    incomplete flag. This function never rejects a clip; Stage 6.3
    verification remains the completion gate.
    """
    path = Path(path)
    if not path.is_file():
        raise QcInputError(f"QC input not found: {path}")
    if ffmpeg_getter is None:
        ffmpeg = ffmpeg_module.get_ffmpeg()
    else:
        ffmpeg = ffmpeg_getter()
    if not ffmpeg:
        return _error_result(QC_FFMPEG_MISSING, "FFmpeg is not available on this system.")
    has_audio, duration = _probe_streams(path)
    vf, af = _qc_filter_args()
    cmd = [ffmpeg, "-i", str(path), "-vf", vf, "-af", af, "-f", "null", "-"]
    run = _run_qc_pass(cmd, timeout_seconds)
    if run["error"] == "spawn":
        return _error_result(QC_SPAWN_FAILED, "QC FFmpeg pass could not start.")
    if run["error"] == "timeout":
        return _error_result(QC_TIMEOUT, "QC FFmpeg pass timed out.")
    if run["error"] == "exit":
        return _error_result(
            QC_NONZERO_EXIT,
            f"QC FFmpeg pass failed (exit code {run['returncode']}).",
        )
    if run.get("detection_overflow"):
        return _error_result(
            QC_DETECTION_OVERFLOW,
            "Too many QC detection log lines; measurements are incomplete.",
        )

    # Prefer the retained detection-marker lines: they carry all
    # black/freeze/silence/volumedetect evidence even when the
    # diagnostic stderr tail has been truncated.
    if "detection_lines" in run:
        parse_text = "\n".join(run["detection_lines"])
    else:
        parse_text = run["stderr"]
    parsed = parse_qc_output(parse_text, clip_duration=duration)
    result = _base_result()
    result["measured"]["duration_seconds"] = duration
    for event in parsed["incomplete_events"]:
        result["incomplete"] = True
        result["findings"].append(
            _finding(QC_MALFORMED_OUTPUT, "error", f"Malformed QC event sequence: {event}.")
        )
    audio_present = parsed["audio"]["present"]
    if has_audio is None:
        result["measured"]["has_audio"] = audio_present
    else:
        result["measured"]["has_audio"] = has_audio
        if has_audio != audio_present:
            result["incomplete"] = True
            result["findings"].append(
                _finding(
                    QC_MALFORMED_OUTPUT,
                    "error",
                    "Audio stream detection could not be confirmed from the FFmpeg pass output.",
                )
            )
    audio = parsed["audio"]
    if audio["present"] and (audio["mean_db"] is None or audio["peak_db"] is None):
        result["incomplete"] = True
        result["findings"].append(
            _finding(
                QC_MALFORMED_OUTPUT,
                "error",
                "Audio measurements are incomplete: mean or peak missing.",
            )
        )
    result["measured"]["audio"] = parsed["audio"]
    result["measured"]["black_segments"] = parsed["black_segments"]
    result["measured"]["frozen_segments"] = parsed["frozen_segments"]
    result["measured"]["silence_segments"] = parsed["silence_segments"]

    for segment in parsed["black_segments"]:
        result["findings"].append(_segment_finding(QC_BLACK_SEGMENT, segment))
    for segment in parsed["frozen_segments"]:
        result["findings"].append(_segment_finding(QC_FROZEN_SEGMENT, segment))
    for segment in parsed["silence_segments"]:
        result["findings"].append(_segment_finding(QC_SILENCE_SEGMENT, segment))

    if audio["present"]:
        if audio["mean_db"] is not None and audio["mean_db"] < QUIET_MEAN_DB:
            result["findings"].append(
                _finding(
                    QC_AUDIO_QUIET,
                    "warn",
                    "Audio mean level {:.1f} dB is below the quiet threshold ({:.1f} dB).".format(
                        audio["mean_db"], QUIET_MEAN_DB
                    ),
                )
            )
        if audio["peak_db"] is not None and audio["peak_db"] >= HOT_PEAK_DB:
            result["findings"].append(
                _finding(
                    QC_AUDIO_HOT,
                    "warn",
                    "Audio peak level {:.1f} dB is at or above the hot threshold ({:.1f} dB).".format(
                        audio["peak_db"], HOT_PEAK_DB
                    ),
                )
            )
    return _finalize(result)

