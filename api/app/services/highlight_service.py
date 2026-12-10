"""Highlight candidate detection (Stage 6.2).

Deterministic, evidence-based ranking of potentially valuable moments in a
transcribed source video. Scores are transparent heuristics over transcript
evidence — not measured audience engagement and not a virality prediction.

Pipeline: sanitize transcript segments -> sliding candidate windows ->
component scoring (hook / information / completeness / narrative /
standalone / engagement / duration fit) -> diversity-aware selection ->
optional validated AI refinement of titles/rationales (timestamps and
evidence always remain the deterministic ones).
"""

import json
import math
import re
from typing import Optional

from .ai_service import AiError

DETECTOR_VERSION = "highlights-v1"
MIN_CANDIDATE_SECONDS = 12.0
MAX_CANDIDATE_SECONDS = 90.0
TARGET_CANDIDATE_SECONDS = 45.0
MAX_CANDIDATES = 12
_MAX_WINDOW_SEGMENTS = 60
_MAX_EVIDENCE_QUOTES = 4
_MAX_QUOTE_CHARS = 200
_OVERLAP_SUPPRESS_RATIO = 0.30
_SIMILARITY_SUPPRESS = 0.60

# Overall score = weighted mean of components (weights sum to 1.0).
WEIGHTS = {
    "hook": 0.18,
    "information": 0.22,
    "completeness": 0.16,
    "narrative": 0.14,
    "standalone": 0.16,
    "engagement": 0.06,
    "duration_fit": 0.08,
}

_WORD_RE = re.compile(r"[a-z0-9']+")
_NUMBER_RE = re.compile(r"\d")
_CAPITAL_RE = re.compile(r"\b[A-Z][a-z]{2,}\b")

STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "of", "at",
    "by", "for", "with", "about", "to", "from", "in", "on", "is", "are",
    "was", "were", "be", "been", "being", "it", "its", "this", "that",
    "these", "those", "i", "you", "he", "she", "we", "they", "my", "your",
    "his", "her", "our", "their", "me", "him", "us", "them", "so", "as",
    "do", "does", "did", "have", "has", "had", "will", "would", "can",
    "could", "should", "may", "might", "just", "really", "very", "also",
    "than", "too", "when", "where", "which", "who", "what",
}

QUESTION_STARTERS = {
    "why", "how", "what", "when", "who", "which", "can", "could", "do",
    "does", "did", "is", "are", "have", "has", "imagine", "ever",
}
HOOK_WORDS = {
    "secret", "mistake", "never", "always", "truth", "actually", "surprising",
    "shocking", "nobody", "everyone", "stop", "warning", "dangerous",
    "powerful", "simple", "exactly", "finally",
}
EXPLAIN_MARKERS = {
    "because", "means", "example", "reason", "step", "first", "second",
    "finally", "how", "works", "cause", "result", "effect", "so",
}
PAYOFF_MARKERS = (
    "turns out", "the result", "finally", "that's why", "that is why",
    "in the end", "so then", "and then", "discovered", "realized",
    "realised", "the answer", "in fact",
)
CONTEXT_DEPENDENT_OPENERS = {
    "and", "but", "so", "this", "that", "it", "they", "he", "she", "them",
    "those", "these", "then",
}
CONTEXT_REFERENCES = (
    "as i said", "as mentioned", "like i mentioned", "earlier i",
    "last time", "previous video", "in the last video", "before that",
)
SUPERLATIVES = {
    "best", "worst", "biggest", "smallest", "fastest", "slowest", "most",
    "least", "never", "always", "everyone", "nobody", "amazing",
    "incredible", "unbelievable",
}

_RATIONALE_PHRASES = {
    "hook": "opens with a strong hook",
    "information": "packed with concrete detail",
    "completeness": "a complete thought from start to finish",
    "narrative": "builds to a clear payoff",
    "standalone": "understandable on its own",
    "engagement": "energetic, direct delivery",
}


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def sanitize_segments(raw, duration_seconds: float) -> list[dict]:
    """Defensively normalize analysis transcript segments.

    Invalid entries (non-finite, inverted, beyond duration, oversized) are
    dropped — never repaired into invented evidence. Output is sorted and
    non-overlapping.
    """
    if not isinstance(raw, list) or not _finite(duration_seconds) or float(duration_seconds) <= 0:
        return []
    duration = float(duration_seconds)
    cleaned: list[dict] = []
    for seg in raw:
        if not isinstance(seg, dict):
            continue
        start, end, text = seg.get("start"), seg.get("end"), seg.get("text")
        if not (_finite(start) and _finite(end)) or not isinstance(text, str):
            continue
        text = text.strip()
        if not text or len(text) > 5000:
            continue
        start_f = max(0.0, float(start))
        end_f = float(end)
        if end_f <= start_f or start_f >= duration:
            continue
        end_f = min(end_f, duration)
        if end_f <= start_f:
            continue
        cleaned.append(
            {"start": round(start_f, 3), "end": round(end_f, 3), "text": text}
        )
    cleaned.sort(key=lambda s: s["start"])
    result: list[dict] = []
    last_end = 0.0
    for seg in cleaned:
        if seg["start"] < last_end:
            seg = {**seg, "start": round(last_end, 3)}
            if seg["end"] <= seg["start"]:
                continue
        result.append(seg)
        last_end = seg["end"]
    return result


def _ends_terminal(text: str) -> bool:
    stripped = text.rstrip()
    return bool(stripped) and stripped[-1] in ".!?"


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _score_window(segments: list[dict], i: int, j: int) -> dict:
    window = segments[i : j + 1]
    joined = " ".join(s["text"] for s in window)
    words: list[str] = []
    for seg in window:
        words.extend(_words(seg["text"]))
    first_text = window[0]["text"]
    first_words = _words(first_text)
    lower = joined.lower()
    duration = window[-1]["end"] - window[0]["start"]

    # --- hook: question opener, hook lexicon, numbers in the first segment
    hook = 0.0
    if "?" in first_text or (first_words and first_words[0] in QUESTION_STARTERS):
        hook += 0.45
    hook_hits = len(set(first_words) & HOOK_WORDS)
    hook += 0.30 * min(1.0, hook_hits / 2)
    if _NUMBER_RE.search(first_text):
        hook += 0.25

    # --- information: content density, numbers, proper nouns, explanation
    total = max(1, len(words))
    content_unique = {w for w in words if w not in STOPWORDS}
    info = 0.40 * min(1.0, (len(content_unique) / total) * 1.6)
    if _NUMBER_RE.search(joined):
        info += 0.20
    capitals = _CAPITAL_RE.findall(joined)
    info += 0.20 * min(1.0, len(capitals) / 4)
    explain_hits = sum(1 for w in set(words) if w in EXPLAIN_MARKERS)
    info += 0.20 * min(1.0, explain_hits / 3)

    # --- completeness: clean ending, fresh start, multiple sentences
    completeness = 0.0
    if _ends_terminal(window[-1]["text"]):
        completeness += 0.5
    fresh_start = i == 0 or _ends_terminal(segments[i - 1]["text"])
    if fresh_start:
        completeness += 0.3
    sentences = sum(window[k]["text"].count(p) for k in range(len(window)) for p in ".!?")
    if sentences >= 2:
        completeness += 0.2

    # --- narrative: payoff markers, question answered within the window
    payoff_hits = sum(1 for marker in PAYOFF_MARKERS if marker in lower)
    narrative = 0.60 * min(1.0, payoff_hits / 2)
    if ("?" in first_text or (first_words and first_words[0] in QUESTION_STARTERS)) and (
        "because" in lower or "reason" in lower or "means" in lower
    ):
        narrative += 0.40

    # --- standalone: penalize context-dependent openings/references
    standalone = 0.70
    if not fresh_start and first_words and first_words[0] in CONTEXT_DEPENDENT_OPENERS:
        standalone -= 0.30
    if any(ref in lower for ref in CONTEXT_REFERENCES):
        standalone -= 0.20
    if capitals:
        standalone += 0.10
    standalone = _clamp01(standalone)

    # --- engagement: exclamations, second person, superlatives, laughter
    engagement = 0.0
    engagement += 0.40 * min(1.0, joined.count("!") / 2)
    second_person = sum(1 for w in words if w in ("you", "your", "yours"))
    engagement += 0.40 * min(1.0, second_person / 4)
    supers = len(set(words) & SUPERLATIVES)
    engagement += 0.20 * min(1.0, supers / 2)

    # --- duration fit: triangular peak at the target length
    duration_fit = _clamp01(1.0 - abs(duration - TARGET_CANDIDATE_SECONDS) / TARGET_CANDIDATE_SECONDS)

    components = {
        "hook": round(_clamp01(hook), 3),
        "information": round(_clamp01(info), 3),
        "completeness": round(_clamp01(completeness), 3),
        "narrative": round(_clamp01(narrative), 3),
        "standalone": round(standalone, 3),
        "engagement": round(_clamp01(engagement), 3),
        "duration_fit": round(duration_fit, 3),
    }
    score = round(sum(components[k] * WEIGHTS[k] for k in WEIGHTS), 4)
    return {"score": score, "components": components, "words": set(words)}


def _overlap_ratio(a_start, a_end, b_start, b_end) -> float:
    overlap = max(0.0, min(a_end, b_end) - max(a_start, b_start))
    shortest = min(a_end - a_start, b_end - b_start)
    return overlap / shortest if shortest > 0 else 0.0


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _title_for(first_text: str) -> str:
    words = first_text.strip().split()
    title = " ".join(words[:7]).strip(" ,;:.")
    if not title:
        title = "Untitled moment"
    return title[:80]


def _rationale_for(components: dict) -> str:
    ranked = sorted(
        ((k, v) for k, v in components.items() if k != "duration_fit"),
        key=lambda kv: -kv[1],
    )
    phrases = [_RATIONALE_PHRASES[k] for k, v in ranked[:2] if v >= 0.55]
    if not phrases:
        return "Stands out in the transcript."
    return ("; ".join(phrases) + ".").capitalize()


def generate_candidates(segments: list[dict], scenes: list[dict], duration_seconds: float) -> list[dict]:
    """Deterministic candidate generation + scoring + diversity selection.

    Pure function of (segments, scenes, duration): identical inputs and
    configuration always produce identical ranked candidates.
    """
    duration = float(duration_seconds)
    n = len(segments)
    scored: list[dict] = []
    for i in range(n):
        start = segments[i]["start"]
        for j in range(i, min(n, i + _MAX_WINDOW_SEGMENTS)):
            end = segments[j]["end"]
            span = end - start
            if span > MAX_CANDIDATE_SECONDS:
                break
            if span < MIN_CANDIDATE_SECONDS:
                continue
            result = _score_window(segments, i, j)
            scored.append(
                {
                    "i": i,
                    "j": j,
                    "start": round(start, 3),
                    "end": round(end, 3),
                    "duration": round(span, 3),
                    **result,
                }
            )

    scored.sort(key=lambda c: (-c["score"], c["start"], c["i"], c["j"]))
    selected: list[dict] = []
    for cand in scored:
        duplicate = False
        for chosen in selected:
            if _overlap_ratio(cand["start"], cand["end"], chosen["start"], chosen["end"]) > _OVERLAP_SUPPRESS_RATIO:
                duplicate = True
                break
            if _jaccard(cand["words"], chosen["words"]) > _SIMILARITY_SUPPRESS:
                duplicate = True
                break
        if duplicate:
            continue
        selected.append(cand)
        if len(selected) >= MAX_CANDIDATES:
            break

    scene_starts = []
    if isinstance(scenes, list):
        for idx, scene in enumerate(scenes):
            if isinstance(scene, dict) and _finite(scene.get("start")) and _finite(scene.get("end")):
                scene_starts.append((idx, float(scene["start"]), float(scene["end"])))

    candidates: list[dict] = []
    for rank, cand in enumerate(selected, start=1):
        window = segments[cand["i"] : cand["j"] + 1]
        # Evidence quotes: first, last, and evenly spaced middles (bounded).
        quote_idx: list[int] = []
        total = len(window)
        picks = {0, total - 1}
        if total > 2:
            picks.add(total // 2)
        for pick in sorted(picks)[:_MAX_EVIDENCE_QUOTES]:
            seg = window[pick]
            quote_idx.append(
                {"start": seg["start"], "end": seg["end"], "text": seg["text"][:_MAX_QUOTE_CHARS]}
            )
        scene_refs = [
            idx for idx, s_start, s_end in scene_starts
            if s_start < cand["end"] and s_end > cand["start"]
        ]
        candidates.append(
            {
                "rank": rank,
                "start_seconds": cand["start"],
                "end_seconds": cand["end"],
                "duration_seconds": cand["duration"],
                "score": cand["score"],
                "components": cand["components"],
                "title": _title_for(window[0]["text"]),
                "rationale": _rationale_for(cand["components"]),
                "evidence": quote_idx,
                "scenes": scene_refs,
                "standalone": cand["components"]["standalone"] >= 0.5,
                "_excerpt": " ".join(s["text"] for s in window)[:600],
            }
        )
    return candidates


# --- Optional AI refinement (validated, timestamps are never AI-sourced) --

_AI_SYSTEM = (
    "You improve short-form video highlight metadata. You receive candidate "
    "moments with excerpts. For each candidate return a concise title, a "
    "one-sentence reason it may be valuable, and whether it is understandable "
    "on its own. Respond with JSON only: "
    '{"candidates": [{"index": 0, "title": "...", "why": "...", "standalone": true}]}. '
    "Do not invent timestamps or evidence."
)


def _parse_ai_refinements(text: str, valid_indices: set[int]) -> dict[int, dict]:
    """Parse + strictly validate the AI response. Invalid items are dropped."""
    if not isinstance(text, str) or not text.strip():
        return {}
    decoder = json.JSONDecoder()
    start = text.find("{")
    if start < 0:
        return {}
    try:
        parsed, _ = decoder.raw_decode(text[start:])
    except ValueError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    items = parsed.get("candidates")
    if not isinstance(items, list) or len(items) > len(valid_indices):
        return {}
    accepted: dict[int, dict] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        if isinstance(index, bool) or not isinstance(index, int):
            continue
        if index not in valid_indices or index in accepted:
            continue
        title = item.get("title")
        why = item.get("why")
        standalone = item.get("standalone")
        if not isinstance(title, str) or not isinstance(why, str):
            continue
        title = title.strip()
        why = why.strip()
        if not (1 <= len(title) <= 120) or not (1 <= len(why) <= 300):
            continue
        if not isinstance(standalone, bool):
            continue
        accepted[index] = {"title": title, "why": why, "standalone": standalone}
    return accepted


def refine_with_ai(provider, candidates: list[dict]) -> int:
    """Apply validated AI titles/rationales. Returns number of items refined.

    Timestamps, scores, and evidence are never taken from the model; on any
    provider or parse failure the deterministic candidates stand unchanged.
    """
    if provider is None or not candidates:
        return 0
    payload = [
        {
            "index": idx,
            "start": cand["start_seconds"],
            "end": cand["end_seconds"],
            "excerpt": cand.get("_excerpt", ""),
        }
        for idx, cand in enumerate(candidates)
    ]
    user = (
        "Candidates (JSON):\n"
        + json.dumps(payload)
        + "\nReturn refinements as JSON only, one object per candidate index."
    )
    try:
        text, _ = provider.complete(system=_AI_SYSTEM, user=user)
    except AiError:
        return 0
    accepted = _parse_ai_refinements(text, set(range(len(candidates))))
    for idx, refinement in accepted.items():
        candidates[idx]["title"] = refinement["title"]
        candidates[idx]["rationale"] = refinement["why"]
        candidates[idx]["standalone"] = refinement["standalone"]
    return len(accepted)
