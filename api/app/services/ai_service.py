"""Optional AI script assistance (Stage 5.1).

A thin provider protocol plus one OpenAI-compatible implementation. The
service only ever returns *proposals* — it performs no database writes, so
an AI failure can never corrupt projects, scripts, storyboards or renders.
Provider credentials come from server-side settings and are never logged
or returned to clients.
"""

import json
import logging
import math
import time
from dataclasses import dataclass
from typing import Optional, Protocol
from urllib.parse import urlparse

import httpx

logger = logging.getLogger("e2mc.ai")

MAX_TITLE_CHARS = 200
MAX_CONTENT_CHARS = 20_000
MAX_OUTPUT_TOKENS = 2500
MAX_RESPONSE_BYTES = 1024 * 1024  # 1 MiB hard cap, enforced while streaming
MAX_STORYBOARD_SCENES = 100
MAX_STORYBOARD_SCRIPT_CHARS = 60_000
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}

_SYSTEM_PROMPT = (
    "You write narration scripts for short documentary videos. "
    'Respond with JSON only, exactly: {"title": string, "content": string}. '
    "The content is Markdown: use # headings for scene sections and blank "
    "lines between paragraphs. Keep it concise (roughly 150-400 words) "
    "unless asked otherwise. Do not include explanations outside the JSON."
)


class AiError(Exception):
    """Base class for controlled AI failures surfaced to the router."""


class AiTimeout(AiError):
    pass


class AiProviderError(AiError):
    pass


class AiBadResponse(AiError):
    pass


@dataclass
class AiProposal:
    title: str
    content: str
    model: str


class AiProvider(Protocol):
    model: str

    def complete(self, *, system: str, user: str) -> tuple[str, Optional[int]]:
        """Return (assistant text, total token usage if the provider reports it)."""
        ...


def _is_loopback(host: Optional[str]) -> bool:
    return (host or "").lower() in LOOPBACK_HOSTS


def build_provider(settings, transport: Optional[httpx.BaseTransport] = None) -> Optional["OpenAICompatibleProvider"]:
    """Build the configured provider, or None when AI is unavailable.

    Safe-by-default: disabled unless enabled, a model is set, the base URL
    is https (or http on loopback only), and remote providers have a key.
    """
    if not getattr(settings, "ai_enabled", False):
        return None
    model = (getattr(settings, "ai_model", "") or "").strip()
    if not model:
        return None
    base_url = (getattr(settings, "ai_base_url", "") or "").strip().rstrip("/")
    parsed = urlparse(base_url)
    if not parsed.hostname:
        return None
    api_key = getattr(settings, "ai_api_key", "") or ""
    if parsed.scheme == "https":
        if not api_key:
            return None
    elif parsed.scheme == "http" and _is_loopback(parsed.hostname):
        pass  # Local compatible server; a key is optional.
    else:
        return None
    return OpenAICompatibleProvider(
        base_url=base_url,
        api_key=api_key,
        model=model,
        timeout_seconds=settings.ai_timeout_seconds,
        transport=transport,
    )


class OpenAICompatibleProvider:
    """Minimal chat-completions client for OpenAI-compatible HTTP APIs."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.model = model
        self._timeout = timeout_seconds
        self._transport = transport

    def complete(self, *, system: str, user: str) -> tuple[str, Optional[int]]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.7,
            "max_tokens": MAX_OUTPUT_TOKENS,
        }
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                with client.stream(
                    "POST", f"{self._base_url}/chat/completions", json=payload, headers=headers
                ) as response:
                    response.raise_for_status()
                    body = self._read_capped(response)
        except AiBadResponse:
            raise
        except httpx.TimeoutException as exc:
            raise AiTimeout("AI provider timed out.") from exc
        except httpx.HTTPError as exc:
            raise AiProviderError("AI provider request failed.") from exc

        try:
            data = json.loads(body)
            text = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise AiBadResponse("AI provider returned an unusable response.") from exc
        if not isinstance(text, str):
            raise AiBadResponse("AI provider returned an unusable response.")
        usage = data.get("usage") if isinstance(data, dict) else None
        tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
        return text, tokens if isinstance(tokens, int) and not isinstance(tokens, bool) else None

    @staticmethod
    def _read_capped(response: httpx.Response) -> bytes:
        """Read a streamed response, rejecting bodies over the byte cap
        while reading (never fully buffering an oversized response)."""
        declared = response.headers.get("content-length")
        if declared is not None:
            try:
                if int(declared) > MAX_RESPONSE_BYTES:
                    raise AiBadResponse("AI provider response too large.")
            except ValueError:
                pass
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_bytes(64 * 1024):
            total += len(chunk)
            if total > MAX_RESPONSE_BYTES:
                raise AiBadResponse("AI provider response too large.")
            chunks.append(chunk)
        return b"".join(chunks)


def _log(project_id: str, mode: str, model: str, latency_ms: int, outcome: str, tokens: Optional[int]) -> None:
    logger.info(
        "ai assist project=%s mode=%s model=%s latency_ms=%d outcome=%s tokens=%s",
        project_id,
        mode,
        model,
        latency_ms,
        outcome,
        tokens if tokens is not None else "-",
    )


def _strip_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped


def parse_proposal(text: str, fallback_title: str) -> AiProposal:
    """Parse provider output into a validated proposal (never truncates)."""
    candidate = _strip_fences(text or "")
    title = (fallback_title or "").strip()
    content = candidate
    if candidate.startswith("{"):
        try:
            data = json.loads(candidate)
        except ValueError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("content"), str):
            content = data["content"]
            if isinstance(data.get("title"), str) and data["title"].strip():
                title = data["title"].strip()
    content = content.strip()
    title = title.strip() or "Untitled script"
    if not content:
        raise AiBadResponse("AI provider returned an empty response.")
    if len(title) > MAX_TITLE_CHARS:
        raise AiBadResponse("AI provider returned an over-long title.")
    if len(content) > MAX_CONTENT_CHARS:
        raise AiBadResponse("AI provider returned over-long content.")
    return AiProposal(title=title, content=content, model="")


def assist_script(
    provider: AiProvider,
    *,
    project_id: str,
    project_title: str,
    project_description: str,
    mode: str,
    brief: str,
    content: str = "",
    fallback_title: str = "",
) -> AiProposal:
    """Return a validated draft proposal. Performs no persistence."""
    context = (
        f"Project title: {project_title or '(untitled)'}\n"
        f"Project description: {project_description or '(none)'}\n"
    )
    if mode == "rewrite":
        user = (
            f"{context}\nCurrent script:\n{content}\n\n"
            f"Rewrite instruction:\n{brief}\n\n"
            "Rewrite the script accordingly. Keep the same title unless a better one fits."
        )
    else:
        user = f"{context}\nBrief:\n{brief}\n\nWrite the script draft now."

    started = time.monotonic()
    try:
        text, tokens = provider.complete(system=_SYSTEM_PROMPT, user=user)
    except AiTimeout:
        _log(project_id, mode, provider.model, int((time.monotonic() - started) * 1000), "timeout", None)
        raise
    except AiError:
        _log(project_id, mode, provider.model, int((time.monotonic() - started) * 1000), "provider_error", None)
        raise

    try:
        proposal = parse_proposal(text, fallback_title=fallback_title or project_title)
    except AiBadResponse:
        _log(project_id, mode, provider.model, int((time.monotonic() - started) * 1000), "bad_response", tokens)
        raise
    proposal.model = provider.model
    _log(project_id, mode, provider.model, int((time.monotonic() - started) * 1000), "success", tokens)
    return proposal


_STORYBOARD_PROMPT_VERSION = "storyboard-v1"
_STORYBOARD_SYSTEM_PROMPT = (
    "You divide narration scripts into coherent visual scenes for short "
    "documentary videos. Respond with JSON only, exactly: "
    '{"scenes": [{"title": string, "subtitle": string, '
    '"duration_seconds": number, "seed": integer}]}. '
    "Preserve the script's meaning and wording for narration; do not invent "
    "facts absent from the source script. Give each scene a short useful "
    "title and the narration text for that scene as its subtitle. Estimate "
    "durations at roughly 2.5 words per second (minimum 3 seconds). Choose "
    "varied visual seeds that suit each scene visually. Avoid duplicating "
    "scenes unnecessarily. Return at most 100 scenes. "
    "Do not include explanations outside the JSON."
)


def parse_storyboard_proposal(text: str) -> list[dict]:
    """Validate raw provider output into trusted proposal scene dicts.

    Returns dicts with only title/subtitle/duration_seconds/seed. Any
    invalid item rejects the whole proposal (no partial acceptance, no
    silent truncation).
    """
    candidate = _strip_fences(text or "")
    try:
        data = json.loads(candidate)
    except ValueError as exc:
        raise AiBadResponse("AI provider returned an unusable response.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("scenes"), list):
        raise AiBadResponse("AI provider returned an unusable response.")
    raw_scenes = data["scenes"]
    if not raw_scenes or len(raw_scenes) > MAX_STORYBOARD_SCENES:
        raise AiBadResponse("AI provider returned an invalid scene list.")

    scenes: list[dict] = []
    for index, item in enumerate(raw_scenes, start=1):
        if not isinstance(item, dict):
            raise AiBadResponse("AI provider returned an invalid scene.")
        subtitle = item.get("subtitle")
        if not isinstance(subtitle, str) or not subtitle.strip() or len(subtitle) > 5000:
            raise AiBadResponse("AI provider returned an invalid scene subtitle.")
        title = item.get("title")
        if title is None or (isinstance(title, str) and not title.strip()):
            title = f"Scene {index}"
        if not isinstance(title, str) or len(title) > MAX_TITLE_CHARS:
            raise AiBadResponse("AI provider returned an invalid scene title.")
        duration = item.get("duration_seconds")
        if (
            isinstance(duration, bool)
            or not isinstance(duration, (int, float))
            or not math.isfinite(duration)
            or not (0 < float(duration) <= 3600)
        ):
            raise AiBadResponse("AI provider returned an invalid scene duration.")
        seed = item.get("seed", 200 + index)
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise AiBadResponse("AI provider returned an invalid scene seed.")
        scenes.append(
            {
                "title": title.strip(),
                "subtitle": subtitle.strip(),
                "duration_seconds": float(duration),
                "seed": seed,
            }
        )
    return scenes


def storyboard_draft(
    provider: AiProvider,
    *,
    project_id: str,
    project_title: str,
    project_description: str,
    script_content: str,
) -> tuple[list[dict], str]:
    """Return (validated proposal scenes, prompt version). No persistence."""
    user = (
        f"Project title: {project_title or '(untitled)'}\n"
        f"Project description: {project_description or '(none)'}\n\n"
        f"Script:\n{script_content}\n\n"
        "Divide this script into visual scenes and respond with the JSON proposal."
    )
    started = time.monotonic()
    try:
        text, tokens = provider.complete(system=_STORYBOARD_SYSTEM_PROMPT, user=user)
    except AiTimeout:
        _log(project_id, "storyboard", provider.model, int((time.monotonic() - started) * 1000), "timeout", None)
        raise
    except AiError:
        _log(project_id, "storyboard", provider.model, int((time.monotonic() - started) * 1000), "provider_error", None)
        raise
    try:
        scenes = parse_storyboard_proposal(text)
    except AiBadResponse:
        _log(project_id, "storyboard", provider.model, int((time.monotonic() - started) * 1000), "bad_response", tokens)
        raise
    _log(project_id, "storyboard", provider.model, int((time.monotonic() - started) * 1000), "success", tokens)
    return scenes, _STORYBOARD_PROMPT_VERSION


_SCENE_REFINE_PROMPT_VERSION = "scene-refine-v1"
_SCENE_REFINE_SYSTEM_PROMPT = (
    "You refine one scene of a documentary storyboard script. "
    "Respond with JSON only, exactly: "
    '{"title": string, "subtitle": string, "duration_seconds": number}. '
    "Preserve the scene's meaning and facts; improve clarity, pacing and "
    "flow. The subtitle is the narration for this scene only. Keep the "
    "duration honest for the narration length (about 2.5 words per second). "
    "Do not include explanations outside the JSON."
)
_REFINE_CONTEXT_BUDGET = 8000


@dataclass
class SceneRefinement:
    title: str
    subtitle: str
    duration_seconds: float
    model: str = ""


def _valid_duration(value) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
        and 0 < float(value) <= 3600
    )


def parse_refine_proposal(
    text: str, *, current_title: str, current_duration: float
) -> SceneRefinement:
    """Validate a scene-refinement response. Structured output is strict
    (whole proposal rejected on any invalid field); plain text falls back
    to a subtitle-only proposal retaining current title/duration."""
    candidate = _strip_fences(text or "")
    title = (current_title or "").strip() or "Untitled scene"
    subtitle = candidate
    duration = float(current_duration)
    if candidate.startswith("{") or candidate.startswith("["):
        try:
            data = json.loads(candidate)
        except ValueError as exc:
            if candidate.startswith("{"):
                raise AiBadResponse("AI provider returned an unusable response.") from exc
            data = None  # "["-led plain text (e.g. "[1] ...") keeps the fallback below
        if data is not None:
            if not isinstance(data, dict):
                raise AiBadResponse("AI provider returned an unusable response.")
            raw_subtitle = data.get("subtitle")
            raw_title = data.get("title")
            raw_duration = data.get("duration_seconds")
            if not isinstance(raw_subtitle, str) or not raw_subtitle.strip():
                raise AiBadResponse("AI provider returned an invalid scene subtitle.")
            if raw_title is not None:
                if not isinstance(raw_title, str) or len(raw_title) > MAX_TITLE_CHARS:
                    raise AiBadResponse("AI provider returned an invalid scene title.")
                if raw_title.strip():
                    title = raw_title.strip()
            if raw_duration is not None:
                if not _valid_duration(raw_duration):
                    raise AiBadResponse("AI provider returned an invalid scene duration.")
                duration = float(raw_duration)
            subtitle = raw_subtitle
    subtitle = subtitle.strip()
    if not subtitle or len(subtitle) > 5000:
        raise AiBadResponse("AI provider returned an invalid scene subtitle.")
    if len(title) > MAX_TITLE_CHARS:
        raise AiBadResponse("AI provider returned an invalid scene title.")
    return SceneRefinement(title=title, subtitle=subtitle, duration_seconds=duration)


def _truncate(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def refine_scene(
    provider: AiProvider,
    *,
    project_id: str,
    project_title: str,
    scene: dict,
    previous: Optional[dict],
    following: Optional[dict],
    instruction: str = "",
) -> SceneRefinement:
    """Return a validated refinement proposal for one scene. No persistence.

    Context is built server-side from persisted scene dicts and truncated
    to a bounded budget before the provider call.
    """
    def _block(label: str, item: Optional[dict], narration_limit: int) -> str:
        if not item:
            return f"{label}: (none)\n"
        return (
            f"{label}:\n"
            f"Title: {_truncate(str(item.get('title') or ''), 200)}\n"
            f"Narration: {_truncate(str(item.get('subtitle') or ''), narration_limit)}\n"
        )

    user = (
        f"Project title: {_truncate(project_title, 200)}\n\n"
        + _block("Previous scene", previous, 800)
        + "\n"
        + (
            f"{_block('Scene to refine', scene, 4000)}"
            f"Duration: {scene.get('duration_seconds')}s\n"
        )
        + "\n"
        + _block("Following scene", following, 800)
    )
    if instruction.strip():
        user += f"\nInstruction: {instruction.strip()[:2000]}\n"
    user += "\nRefine this scene and respond with the JSON proposal."
    if len(user) > _REFINE_CONTEXT_BUDGET:
        user = user[:_REFINE_CONTEXT_BUDGET]

    started = time.monotonic()
    try:
        text, tokens = provider.complete(system=_SCENE_REFINE_SYSTEM_PROMPT, user=user)
    except AiTimeout:
        _log(project_id, "scene_refine", provider.model, int((time.monotonic() - started) * 1000), "timeout", None)
        raise
    except AiError:
        _log(project_id, "scene_refine", provider.model, int((time.monotonic() - started) * 1000), "provider_error", None)
        raise
    try:
        proposal = parse_refine_proposal(
            text,
            current_title=str(scene.get("title") or ""),
            current_duration=float(scene.get("duration_seconds") or 6),
        )
    except AiBadResponse:
        _log(project_id, "scene_refine", provider.model, int((time.monotonic() - started) * 1000), "bad_response", tokens)
        raise
    proposal.model = provider.model
    _log(project_id, "scene_refine", provider.model, int((time.monotonic() - started) * 1000), "success", tokens)
    return proposal
