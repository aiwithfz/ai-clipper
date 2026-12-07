"""AI steps: pick the best Shorts moments, write metadata, and turn the Hindi (Devanagari)
transcript into Hinglish (Roman script) captions. Which AI answers (Gemini, ChatGPT, Claude or a
local Ollama model) is chosen in the app's AI settings — see llm.py."""
from __future__ import annotations

import json
import math

from . import llm
from .llm import AIError  # noqa: F401  (re-exported for callers)


def _ask_json(system: str, user: str, schema: dict, max_tokens: int = 32000) -> dict:
    return llm.ask_json(system, user, schema, max_tokens)


def _small_local_model() -> bool:
    """Local Ollama models have a small context window: send them shorter pieces."""
    p, m = llm.current()
    return p == "ollama" and not llm.is_cloud_model(m)


# ---------------------------------------------------------------- moments

CLIP_SCHEMA = {
    "type": "object",
    "properties": {
        "clips": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "start": {"type": "number", "description": "start time in seconds"},
                    "end": {"type": "number", "description": "end time in seconds"},
                    "score": {"type": "integer", "description": "1-10 viral potential"},
                    "hook": {"type": "string", "description": "why the first 3 seconds grab attention"},
                    "reason": {"type": "string", "description": "why this works as a standalone Short"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["start", "end", "score", "hook", "reason", "title", "description", "tags"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["clips"],
    "additionalProperties": False,
}

MOMENTS_SYSTEM = """You are a senior YouTube Shorts editor for an Indian tech-tutorial creator who speaks Hindi/Hinglish.
You receive a timestamped transcript (Whisper, Devanagari; English tech words may appear in Devanagari or may be misheard) of a screen-recorded tutorial.

Pick the moments that will perform best as standalone YouTube Shorts:
- Strong hook in the first 2-3 seconds (a problem, a surprising claim, a result, "ye trick...", a question).
- Self-contained: a viewer who never saw the long video understands it. No "jaise maine pehle bataya".
- A clear payoff: a tip, a fix, a shortcut, a before/after, a finished result.
- Start at the beginning of a sentence and end after a complete thought — never mid-sentence.
- Skip intros, outros, sponsor reads, "like and subscribe", long silences and setup waffle.
- Clips must not overlap. Use the exact segment times from the transcript as boundaries.

Write metadata for each clip:
- title: catchy Hinglish (Roman script) or English, max 70 characters, honest (no fake clickbait), may end with one relevant emoji. No #Shorts (added later).
- description: 2-4 short lines in Hinglish (Roman script): what the viewer learns, then a line pointing to the full tutorial on the channel, then 3-5 relevant hashtags.
- tags: 10-15 search phrases people actually type (mix English + Hinglish), lowercase, no '#'.
Score honestly: 9-10 only for truly scroll-stopping moments."""


def _fmt_transcript(segments: list[dict]) -> str:
    return "\n".join(f"[{s['start']:.1f}-{s['end']:.1f}] {s['text']}" for s in segments if s["text"])


def pick_moments(segments: list[dict], count: int, min_s: int, max_s: int,
                 notes: str = "", min_score: int = 0) -> list[dict]:
    text_len = len(_fmt_transcript(segments))
    limit = 9000 if _small_local_model() else 10 ** 9
    if text_len > limit and len(segments) > 1:
        # split into pieces that fit, ask each for its share, keep the best overall
        pieces, cur, size = [], [], 0
        for seg in segments:
            n = len(seg["text"]) + 20
            if cur and size + n > limit:
                pieces.append(cur)
                cur, size = [], 0
            cur.append(seg)
            size += n
        if cur:
            pieces.append(cur)
        out = []
        for piece in pieces:
            share = max(1, math.ceil(count * len(piece) / len(segments)) + 1)
            out += _pick_once(piece, share, min_s, max_s, notes, min_score)
        return sorted(out, key=lambda c: -c.get("score", 0))[: max(count * 2, count)]
    return _pick_once(segments, count, min_s, max_s, notes, min_score)


def _pick_once(segments: list[dict], count: int, min_s: int, max_s: int,
               notes: str = "", min_score: int = 0) -> list[dict]:
    user = (
        f"Find up to {count} Shorts, each between {min_s} and {max_s} seconds long"
        + (f", and only return clips that deserve a score of {min_score} or more (return none if nothing qualifies)" if min_score else "")
        + ".\n"
        + (f"Creator's notes about this video: {notes}\n" if notes else "")
        + "\nTranscript:\n" + _fmt_transcript(segments)
    )
    data = _ask_json(MOMENTS_SYSTEM, user, CLIP_SCHEMA)
    clips = sorted(data.get("clips", []), key=lambda c: -c.get("score", 0))
    return [c for c in clips if c.get("score", 0) >= min_score]


# ---------------------------------------------------------------- hinglish

ROMAN_SCHEMA = {
    "type": "object",
    "properties": {
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "words": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id", "words"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["lines"],
    "additionalProperties": False,
}

ROMAN_SYSTEM = """You convert Whisper caption lines from a Hindi/Hinglish tech tutorial into Hinglish captions in Roman script, the way Indian YouTubers type them.
Rules:
- Hindi words -> natural Roman Hinglish: "है"->"hai", "नहीं"->"nahi", "कैसे"->"kaise", "करेंगे"->"karenge".
- English words written in Devanagari -> proper English spelling: "क्लिक"->"click", "सेटिंग्स"->"settings", "डाउनलोड"->"download".
- Keep product/tech names correctly spelled and capitalised (Windows, Chrome, Python, OBS, YouTube, VS Code).
- Fix obvious mishearings using the surrounding context.
- Return the SAME number of words for each line whenever possible (one output word per input word), same order.
- No punctuation except ? and !. Do not add or drop meaning."""


def romanize(lines: list[list[str]]) -> list[list[str]]:
    """lines: list of word lists -> same structure in Hinglish Roman script."""
    if not lines:
        return []
    result: list[list[str]] = [list(l) for l in lines]
    batch = 40 if _small_local_model() else 150
    for i in range(0, len(lines), batch):
        part = [{"id": i + j, "words": l} for j, l in enumerate(lines[i:i + batch])]
        data = _ask_json(ROMAN_SYSTEM, json.dumps(part, ensure_ascii=False), ROMAN_SCHEMA, 32000)
        for item in data.get("lines", []):
            if 0 <= item["id"] < len(result) and item["words"]:
                result[item["id"]] = item["words"]
    return result
