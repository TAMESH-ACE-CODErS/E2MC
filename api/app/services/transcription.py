"""Speech transcription (Stage 6.1).

A small protocol plus one OpenAI-compatible HTTP implementation. Reuses the
Stage 5.1 configuration envelope (server-side key, loopback-https rule,
single attempt, typed errors); responses are stream-read under a byte cap
so an oversized provider body can never buffer unboundedly in memory.
"""

import json
from pathlib import Path
from typing import Optional, Protocol

import httpx

from .ai_service import AiBadResponse, AiProviderError, AiTimeout, build_provider

MAX_TRANSCRIPT_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_SEGMENTS = 10_000
MAX_SEGMENT_CHARS = 5_000


class Transcriber(Protocol):
    model: str
    engine: str

    def transcribe(self, audio_path: Path) -> list[dict]:
        """Return validated segments: [{start, end, text}] (seconds)."""
        ...


def build_transcriber(settings, transport: Optional[httpx.BaseTransport] = None):
    """Return an HTTP transcriber only when the AI config gate passes."""
    probe = build_provider(settings, transport=transport)
    if probe is None:
        return None
    model = (getattr(settings, "ai_transcription_model", "") or "").strip() or probe.model
    return HttpTranscriber(
        base_url=settings.ai_base_url,
        api_key=settings.ai_api_key,
        model=model,
        timeout_seconds=settings.ai_timeout_seconds,
        transport=transport,
    )


class HttpTranscriber:
    engine = "openai-compatible"
    model: str

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self.base_url = self._base_url  # endpoint identity (no credential) for fingerprints
        self._api_key = api_key
        self.model = model
        self._timeout = timeout_seconds
        self._transport = transport

    def transcribe(self, audio_path: Path) -> list[dict]:
        headers = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        try:
            with audio_path.open("rb") as handle:
                files = {"file": ("audio.wav", handle, "audio/wav")}
                data = {"model": self.model, "response_format": "verbose_json"}
                with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                    with client.stream(
                        "POST",
                        f"{self._base_url}/audio/transcriptions",
                        files=files,
                        data=data,
                        headers=headers,
                    ) as response:
                        response.raise_for_status()
                        body = _read_capped(response)
        except AiBadResponse:
            raise
        except httpx.TimeoutException as exc:
            raise AiTimeout("Transcription provider timed out.") from exc
        except httpx.HTTPError as exc:
            raise AiProviderError("Transcription provider request failed.") from exc

        try:
            parsed = json.loads(body)
        except ValueError as exc:
            raise AiBadResponse("Transcription provider returned an unusable response.") from exc
        return validate_segments(parsed)


def _read_capped(response: httpx.Response) -> bytes:
    declared = response.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > MAX_TRANSCRIPT_RESPONSE_BYTES:
                raise AiBadResponse("Transcription response too large.")
        except ValueError:
            pass
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes(64 * 1024):
        total += len(chunk)
        if total > MAX_TRANSCRIPT_RESPONSE_BYTES:
            raise AiBadResponse("Transcription response too large.")
        chunks.append(chunk)
    return b"".join(chunks)


def validate_segments(parsed, duration_seconds: Optional[float] = None) -> list[dict]:
    """Strictly validate provider transcript segments (no silent repair)."""
    if not isinstance(parsed, dict):
        raise AiBadResponse("Transcription provider returned an unusable response.")
    raw = parsed.get("segments")
    if raw is None:
        # A text-only response is an unsupported shape, not an empty
        # transcript: never present it as a successful empty result.
        text = parsed.get("text")
        if isinstance(text, str) and text.strip():
            raise AiBadResponse(
                "Transcription provider returned an unsupported response shape."
            )
        return []
    if not isinstance(raw, list) or len(raw) > MAX_SEGMENTS:
        raise AiBadResponse("Transcription provider returned an invalid segment list.")

    segments: list[dict] = []
    previous_end = 0.0
    for item in raw:
        if not isinstance(item, dict):
            raise AiBadResponse("Transcription provider returned an invalid segment.")
        start, end, text = item.get("start"), item.get("end"), item.get("text")
        if (
            isinstance(start, bool)
            or isinstance(end, bool)
            or not isinstance(start, (int, float))
            or not isinstance(end, (int, float))
            or not isinstance(text, str)
            or not text.strip()
            or len(text) > MAX_SEGMENT_CHARS
        ):
            raise AiBadResponse("Transcription provider returned an invalid segment.")
        start_f, end_f = float(start), float(end)
        if start_f < previous_end or end_f <= start_f:
            raise AiBadResponse("Transcription provider returned non-monotonic timestamps.")
        if duration_seconds is not None and end_f > duration_seconds + 0.5:
            raise AiBadResponse("Transcription provider returned out-of-range timestamps.")
        segments.append(
            {"start": round(start_f, 3), "end": round(end_f, 3), "text": text.strip(), "speaker": None}
        )
        previous_end = end_f
    return segments
