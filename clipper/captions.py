"""Builds word-by-word highlighted captions as an .ass subtitle file."""
from __future__ import annotations

from pathlib import Path

from . import config

W, H = 1080, 1920


def clip_words(segments: list[dict], start: float, end: float) -> list[dict]:
    words = []
    for s in segments:
        if s["end"] < start or s["start"] > end:
            continue
        for w in s["words"]:
            if w["start"] >= start - 0.05 and w["end"] <= end + 0.3:
                words.append({"start": max(0.0, w["start"] - start),
                              "end": min(end - start, w["end"] - start),
                              "word": w["word"], "abs": round(w["start"], 2)})
    return words


def group_lines(words: list[dict], per_line: int) -> list[list[dict]]:
    lines, cur = [], []
    for w in words:
        gap = cur and (w["start"] - cur[-1]["end"] > 0.6)
        if cur and (len(cur) >= per_line or gap):
            lines.append(cur)
            cur = []
        cur.append(w)
        if w["word"].endswith(("।", ".", "?", "!")):
            lines.append(cur)
            cur = []
    if cur:
        lines.append(cur)
    return lines


def apply_text(lines: list[list[dict]], texts: list[list[str]]) -> list[list[dict]]:
    """Swap in Hinglish words, keeping timings. If the word count changed,
    spread the new words evenly over the line's time span."""
    out = []
    for line, new in zip(lines, texts):
        new = [t for t in new if t.strip()] or [w["word"] for w in line]
        if len(new) == len(line):
            out.append([{**w, "word": t} for w, t in zip(line, new)])
        else:
            s, e = line[0]["start"], line[-1]["end"]
            step = (e - s) / len(new)
            out.append([{"start": s + i * step, "end": s + (i + 1) * step, "word": t}
                        for i, t in enumerate(new)])
    return out


def _ts(t: float) -> str:
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _esc(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")")


def write_ass(lines: list[list[dict]], out: Path, face_h: int, banner: str = "",
              duration: float = 0, face_bottom: bool = False) -> Path:
    """face_h: height of the face band (0 = none); face_bottom: that band is below the screen."""
    c = config.get("captions", {}) or {}
    font = c.get("font", "Arial Black")
    size = int(c.get("font_size", 74))
    color = c.get("color", "&H00FFFFFF")
    hl = c.get("highlight_color", "&H0000E5FF")
    upper = bool(c.get("uppercase", False))
    pos = c.get("position", "seam")
    seam = H - face_h if face_bottom else face_h
    y = {"seam": seam, "bottom": H - 430, "center": H // 2}.get(pos, seam)
    if not face_h and pos == "seam":
        y = H - 430

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},{color},{color},&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,7,3,5,60,60,0,1
Style: Banner,{font},64,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,5,0,5,70,70,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    if banner and duration:
        events.append(f"Dialogue: 1,{_ts(0)},{_ts(duration)},Banner,,0,0,0,,"
                      f"{{\\pos({W // 2},{max(200, face_h // 2) if face_h else 330})}}{_esc(banner)}")
    for line in lines:
        words = [(w["word"].upper() if upper else w["word"]) for w in line]
        for i, w in enumerate(line):
            start = w["start"]
            end = line[i + 1]["start"] if i + 1 < len(line) else w["end"] + 0.15
            if end <= start:
                continue
            parts = []
            for j, word in enumerate(words):
                word = _esc(word)
                if j == i:
                    parts.append(f"{{\\c{hl}\\fscx112\\fscy112}}{word}{{\\c{color}\\fscx100\\fscy100}}")
                else:
                    parts.append(word)
            events.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Cap,,0,0,0,,"
                          f"{{\\pos({W // 2},{y})}}" + " ".join(parts))
    out.write_text(header + "\n".join(events) + "\n", encoding="utf-8-sig")
    return out
