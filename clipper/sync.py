"""Find the time offset between the OBS screen recording and the iPhone face video
by matching their audio (both hear your voice).

offset is defined so that:  face_time = screen_time + offset
"""
from __future__ import annotations

import numpy as np

from . import media

ENV_RATE = 200     # envelope samples per second (5 ms resolution)
PCM_RATE = 4000


def _envelope(pcm: np.ndarray) -> np.ndarray:
    hop = PCM_RATE // ENV_RATE
    n = len(pcm) // hop
    frames = pcm[: n * hop].reshape(n, hop)
    env = np.log1p(100 * np.sqrt((frames ** 2).mean(axis=1)))
    env = env - env.mean()
    std = env.std()
    return env / std if std > 0 else env


def _xcorr(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Full cross-correlation via FFT. Index i corresponds to lag (i - (len(b)-1))."""
    n = len(a) + len(b) - 1
    size = 1 << (n - 1).bit_length()
    fa = np.fft.rfft(a, size)
    fb = np.fft.rfft(b[::-1], size)
    return np.fft.irfft(fa * fb, size)[:n]


def global_offset(screen_path: str, face_path: str) -> tuple[float, float]:
    """Return (offset_seconds, confidence). confidence > ~3 is a clean match."""
    a = _envelope(media.read_pcm(screen_path, PCM_RATE))
    b = _envelope(media.read_pcm(face_path, PCM_RATE))
    c = _xcorr(a, b)
    best = int(np.argmax(c))
    lag = best - (len(b) - 1)                 # screen[n + lag] ~ face[n]
    # confidence: peak vs the strongest peak at least 2 s away
    mask = np.ones_like(c, dtype=bool)
    mask[max(0, best - 2 * ENV_RATE): best + 2 * ENV_RATE] = False
    second = c[mask].max() if mask.any() else 0
    conf = float(c[best] / second) if second > 0 else 99.0
    return -lag / ENV_RATE, conf


def creation_time(path: str):
    """Recording start time stored in the file (iPhone and OBS both write it)."""
    from datetime import datetime
    try:
        out = media.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=creation_time",
                         "-of", "default=nw=1:nk=1", str(path)]).stdout.decode().strip()
        return datetime.fromisoformat(out.replace("Z", "+00:00")) if out else None
    except Exception:
        return None


def multi_offsets(screen_path: str, face_paths: list[str],
                  search: float = 30.0) -> list[tuple[float, float]]:
    """Sync several iPhone clips (camera stopped/restarted) against one OBS recording.
    The files' own start timestamps give a first guess; the audio match then finds the
    exact offset within +-`search` seconds of it (whole-file search if no timestamp).
    The long screen audio is decoded only once."""
    a = _envelope(media.read_pcm(screen_path, PCM_RATE))
    screen_ct = creation_time(screen_path)
    out = []
    for fp in face_paths:
        b = _envelope(media.read_pcm(fp, PCM_RATE))
        if len(b) < ENV_RATE * 3:
            out.append((0.0, 0.0))
            continue
        c = _xcorr(a, b)                       # index i  <->  offset = -(i - (len(b)-1)) / ENV_RATE
        face_ct = creation_time(fp)
        lo, hi = 0, len(c)
        if screen_ct and face_ct:
            prior = -(face_ct - screen_ct).total_seconds()
            center = int(-prior * ENV_RATE) + len(b) - 1
            lo, hi = max(0, center - int(search * ENV_RATE)), min(len(c), center + int(search * ENV_RATE))
            if hi - lo < 4 * ENV_RATE:         # timestamp points outside the recording
                lo, hi = 0, len(c)
        region = c[lo:hi]
        best = lo + int(np.argmax(region))
        mask = np.ones_like(region, dtype=bool)
        mask[max(0, best - lo - 2 * ENV_RATE): best - lo + 2 * ENV_RATE] = False
        second = region[mask].max() if mask.any() else 0
        conf = float(c[best] / second) if second > 0 else 99.0
        out.append((-(best - (len(b) - 1)) / ENV_RATE, conf))
    return out


def verify(screen_path: str, face_path: str, offset: float, face_duration: float) -> bool:
    """True if the offset is confirmed: local audio matches at several points agree with it
    (long clips), or the file timestamps agree with it (short clips)."""
    if face_duration > 90:
        checks = [local_offset(screen_path, face_path, -offset + face_duration * p, offset)
                  for p in (0.2, 0.5, 0.8)]
        return all(abs(c - offset) < 0.15 for c in checks)
    s, f = creation_time(screen_path), creation_time(face_path)
    return bool(s and f) and abs(-(f - s).total_seconds() - offset) < 3


def local_offset(screen_path: str, face_path: str, t: float, approx: float,
                 window: float = 60.0, search: float = 1.0) -> float:
    """Refine the offset around screen time t (corrects slow clock drift)."""
    try:
        start = max(0.0, t - window / 2)
        a = _envelope(media.read_pcm(screen_path, PCM_RATE, start, window))
        fstart = max(0.0, start + approx - search)
        b = _envelope(media.read_pcm(face_path, PCM_RATE, fstart, window + 2 * search))
        if len(a) < ENV_RATE * 10 or len(b) < len(a):
            return approx
        # slide a over b: b[k + n] ~ a[n]
        c = _xcorr(b, a)[len(a) - 1:]
        k = int(np.argmax(c[: len(b) - len(a) + 1]))
        refined = (fstart + k / ENV_RATE) - start
        return refined if abs(refined - approx) <= search else approx
    except Exception:
        return approx
