"""Decide where to crop: the face in the iPhone video, and the busy part of the screen."""
from __future__ import annotations

import cv2
import numpy as np

from . import media

_face_cascade = None
_profile_cascade = None


def _cascades():
    global _face_cascade, _profile_cascade
    if _face_cascade is None:
        _face_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        _profile_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_profileface.xml")
    return _face_cascade, _profile_cascade


def face_crop(face_path: str, start: float, duration: float, src_w: int, src_h: int,
              aspect: float, samples: int = 10) -> tuple[int, int, int, int]:
    """Return (x, y, w, h) crop of the face video with the face nicely framed.
    aspect = slot width / slot height."""
    frontal, profile = _cascades()
    scale = 640 / max(src_w, src_h)
    sw, sh = int(src_w * scale) // 2 * 2, int(src_h * scale) // 2 * 2
    boxes = []
    for i in range(samples):
        t = start + duration * (i + 0.5) / samples
        frame = media.read_frame_bgr(face_path, t, sw, sh)
        if frame is None:
            continue
        gray = cv2.equalizeHist(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
        found = frontal.detectMultiScale(gray, 1.1, 6, minSize=(40, 40))
        if len(found) == 0:
            found = profile.detectMultiScale(gray, 1.1, 6, minSize=(40, 40))
        if len(found):
            x, y, w, h = max(found, key=lambda b: b[2] * b[3])
            boxes.append((x / scale, y / scale, w / scale, h / scale))

    if boxes:
        b = np.median(np.array(boxes), axis=0)
        cx, cy, fs = b[0] + b[2] / 2, b[1] + b[3] / 2, max(b[2], b[3])
        crop_h = min(src_h, fs * 2.6)        # face fills ~40% of the slot height
    else:                                    # no face found: centre, upper third
        cx, cy, fs = src_w / 2, src_h * 0.4, 0
        crop_h = src_h
    crop_w = crop_h * aspect
    if crop_w > src_w:
        crop_w, crop_h = src_w, src_w / aspect
    if crop_h > src_h:
        crop_h, crop_w = src_h, src_h * aspect
    x = np.clip(cx - crop_w / 2, 0, src_w - crop_w)
    y = np.clip(cy - crop_h * 0.45, 0, src_h - crop_h)   # a little headroom above the eyes
    return _even(x), _even(y), _even(crop_w), _even(crop_h)


def screen_crop(screen_path: str, start: float, duration: float, src_w: int, src_h: int,
                aspect: float, mode: str = "smart", zoom: float = 1.0,
                ignore: list[int] | None = None) -> dict:
    """Return {"w","h","x","y"} where x may be an FFmpeg time expression that pans
    to wherever things are happening on screen."""
    crop_h = src_h / max(zoom, 1.0)
    crop_w = crop_h * aspect / min(zoom, 1.0)   # zoom < 1: show a wider part of the screen
    if crop_w > src_w:
        crop_w, crop_h = src_w, src_w / aspect
    cw, ch = _even(crop_w), _even(crop_h)
    max_x, max_y = src_w - cw, src_h - ch
    center = {"w": cw, "h": ch, "x": str(_even(max_x / 2)), "y": str(_even(max_y / 2))}
    if mode != "smart" or (max_x < 8 and max_y < 8):
        return center

    # --- activity map: what changes on screen (typing, clicks, cursor, new windows)
    small_w = 320
    small_h = max(2, int(src_h * small_w / src_w) // 2 * 2)
    try:
        frames = media.read_frames(screen_path, start, duration, 2, small_w, small_h)
    except Exception:
        return center
    if len(frames) < 3:
        return center
    diff = (np.abs(np.diff(frames.astype(np.int16), axis=0)) > 14).astype(np.float32)
    # ignore spots that flicker non-stop (spinners, "Thinking…", blinking cursors, clocks):
    # they are tiny but would otherwise pull the crop towards them all the time
    if len(diff) >= 6:
        diff *= (diff.mean(axis=0) < 0.35)[None, :, :]
    if ignore:   # e.g. the webcam overlay in an OBS recording: your face moving is not "screen activity"
        f = small_w / src_w
        ix, iy, iw, ih = ignore
        diff[:, max(0, int(iy * f) - 2): int((iy + ih) * f) + 2,
             max(0, int(ix * f) - 2): int((ix + iw) * f) + 2] = 0
    col = diff.sum(axis=1)                     # (N-1, small_w) activity per column
    row = diff.sum(axis=(0, 2))                # activity per row (whole clip)

    k = small_w / src_w
    win = max(1, int(cw * k))

    def best_x(colsum: np.ndarray) -> tuple[float, float]:
        if colsum.sum() < 5:
            return -1, 0
        sliding = np.convolve(colsum, np.ones(win), "valid")
        # among (near-)best windows, take the one centred on the activity, not the first one
        centroid = float((colsum * np.arange(len(colsum))).sum() / colsum.sum())
        good = np.flatnonzero(sliding >= sliding.max() * 0.97)
        i = int(good[np.argmin(np.abs(good + win / 2 - centroid))])
        return i / k, sliding[i] / colsum.sum()

    # static y (only matters when zoomed in)
    y = max_y / 2
    if max_y > 8 and row.sum() > 5:
        hwin = max(1, int(ch * k))
        sl = np.convolve(row, np.ones(hwin), "valid")
        y = int(np.argmax(sl)) / k
    y = _even(np.clip(y, 0, max_y))

    if max_x < 8:
        return {"w": cw, "h": ch, "x": "0", "y": str(y)}

    # --- pan keyframes every 2 s with hysteresis so the camera doesn't jitter
    step = 4                                   # 4 frames at 2 fps = 2 s
    first, _ = best_x(col[: step * 2].sum(axis=0))
    cur = max_x / 2 if first < 0 else first
    keys = [(0.0, cur)]
    for i in range(step, len(col), step):
        window = col[i: i + step * 2].sum(axis=0)
        bx, share = best_x(window)
        if bx < 0:
            continue
        ci = int(np.clip(cur * k, 0, len(window) - win))
        cur_share = window[ci: ci + win].sum() / max(window.sum(), 1e-6)
        if abs(bx - cur) > src_w * 0.08 and share - cur_share > 0.25:
            cur = bx
            keys.append((i / 2.0, cur))
    keys = [(t, float(np.clip(x, 0, max_x))) for t, x in keys]

    return {"w": cw, "h": ch, "x": _pan_expr(keys, 0.6), "y": str(y)}


def _pan_expr(keys: list[tuple[float, float]], ease: float) -> str:
    """Piecewise expression: hold each x, glide `ease` seconds to the next one."""
    if len(keys) == 1:
        return str(_even(keys[0][1]))
    expr = f"{keys[-1][1]:.0f}"
    for (t0, x0), (t1, x1) in reversed(list(zip(keys, keys[1:]))):
        glide = f"{x0:.0f}+({x1 - x0:.0f})*(t-{t1:.2f})/{ease}"
        expr = f"if(lt(t,{t1:.2f}),{x0:.0f},if(lt(t,{t1 + ease:.2f}),{glide},{expr}))"
    return expr


def _even(v: float) -> int:
    return int(v) // 2 * 2
