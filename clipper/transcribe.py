"""Speech-to-text with word timestamps using faster-whisper on the GPU."""
from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

from . import config, media

_model = None
_lock = threading.Lock()


def _add_cuda_dll_dirs() -> None:
    """pip's nvidia-cublas / nvidia-cudnn wheels put DLLs in site-packages/nvidia/*/bin."""
    if sys.platform != "win32":
        return
    for base in sys.path:
        nv = Path(base) / "nvidia"
        if nv.is_dir():
            for bin_dir in nv.glob("*/bin"):
                os.add_dll_directory(str(bin_dir))
                os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


def has_cuda() -> bool:
    try:
        _add_cuda_dll_dirs()
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def whisper_settings() -> tuple[str, str, str]:
    """(device, compute_type, model). "auto" picks the GPU when there is an NVIDIA card,
    otherwise the CPU with a faster model so it stays usable."""
    device = str(config.get("whisper.device", "auto")).lower()
    if device == "auto":
        device = "cuda" if has_cuda() else "cpu"
    ctype = str(config.get("whisper.compute_type", "auto")).lower()
    if ctype == "auto":
        ctype = "float16" if device == "cuda" else "int8"
    name = str(config.get("whisper.model", "auto"))
    if name == "auto":
        name = "large-v3" if device == "cuda" else "large-v3-turbo"
    return device, ctype, name


def get_model():
    global _model
    with _lock:
        if _model is None:
            _add_cuda_dll_dirs()
            from faster_whisper import WhisperModel
            device, ctype, name = whisper_settings()
            print(f"[whisper] loading {name} on {device} ({ctype}) — first run downloads it (~1.5–3 GB)")
            try:
                _model = WhisperModel(name, device=device, compute_type=ctype)
            except Exception as e:  # GPU problem -> fall back to CPU so the app still works
                print(f"[whisper] {device} failed ({e}); falling back to CPU int8")
                _model = WhisperModel(name, device="cpu", compute_type="int8")
        return _model


_run_lock = threading.Lock()   # one transcription at a time on the GPU


def transcribe(audio_path: str | Path, offset: float = 0.0, progress=None) -> list[dict]:
    """Return segments: [{start, end, text, words:[{start,end,word}]}], times + offset."""
    with _run_lock:
        return _transcribe(audio_path, offset, progress)


def _transcribe(audio_path, offset, progress) -> list[dict]:
    model = get_model()
    audio = media.read_pcm(audio_path, 16000)        # decode with FFmpeg (PyAV-version proof)
    total = len(audio) / 16000 or 1
    segments, _info = model.transcribe(
        audio,
        language=config.get("whisper.language", "hi"),
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        beam_size=5,
        condition_on_previous_text=False,   # avoids repetition loops on long videos
        initial_prompt="यह एक टेक ट्यूटोरियल है। Hinglish, English technical words like click, install, settings, code.",
    )
    out = []
    for seg in segments:
        words = [{"start": round(w.start + offset, 3), "end": round(w.end + offset, 3),
                  "word": w.word.strip()} for w in (seg.words or []) if w.word.strip()]
        out.append({"start": round(seg.start + offset, 3), "end": round(seg.end + offset, 3),
                    "text": seg.text.strip(), "words": words})
        if progress:
            progress(min(1.0, seg.end / total))
    return out


def clean(segments: list[dict], max_gap: float = 1.5) -> list[dict]:
    """Fix Whisper quirks on long recordings:
    - a segment's last word sometimes gets a timestamp minutes later (stretched over silence)
    - garbage replacement characters
    - one 'segment' spanning a long silence -> split at real pauses using word timings."""
    out = []
    for seg in segments:
        words = [dict(w) for w in seg.get("words", []) if w["word"].replace("�", "").strip()]
        for w in words:
            w["word"] = w["word"].replace("�", "").strip()
        for i in range(1, len(words)):
            prev, w = words[i - 1], words[i]
            if w["start"] - prev["end"] > 3 and (i == len(words) - 1 or words[i + 1]["start"] - w["end"] > 3):
                w["start"] = round(prev["end"] + 0.05, 3)      # stray word: pull it back
                w["end"] = round(w["start"] + 0.45, 3)
            if w["end"] - w["start"] > 3:                       # one word can't last 3+ s
                w["end"] = round(w["start"] + 0.6, 3)
        cur: list[dict] = []
        for w in words:
            if cur and w["start"] - cur[-1]["end"] > max_gap:
                out.append(cur)
                cur = []
            cur.append(w)
        if cur:
            out.append(cur)
    return [{"start": ws[0]["start"], "end": ws[-1]["end"],
             "text": " ".join(w["word"] for w in ws), "words": ws} for ws in out]


def transcribe_cached(video_path: str | Path, cache_dir: Path, start: float | None = None,
                      duration: float | None = None, progress=None) -> list[dict]:
    cache = cache_dir / "transcript.json"
    if cache.exists():
        return clean(json.loads(cache.read_text(encoding="utf-8")))
    wav = cache_dir / "audio.wav"
    media.extract_audio(video_path, wav, start, duration)
    segs = transcribe(wav, offset=start or 0.0, progress=progress)
    cache.write_text(json.dumps(segs, ensure_ascii=False), encoding="utf-8")
    wav.unlink(missing_ok=True)
    return clean(segs)
