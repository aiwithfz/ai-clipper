"""Small FFmpeg / ffprobe helpers."""
from __future__ import annotations

import json
import subprocess
from functools import lru_cache
from pathlib import Path

import numpy as np

CREATE_NO_WINDOW = 0x08000000 if hasattr(subprocess, "STARTUPINFO") else 0


def run(cmd: list[str], cwd: str | Path | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, creationflags=CREATE_NO_WINDOW)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace")[-3000:]
        raise RuntimeError(f"{cmd[0]} failed:\n{err}")
    return proc


def probe(path: str | Path) -> dict:
    out = run(["ffprobe", "-v", "error", "-print_format", "json",
               "-show_format", "-show_streams", str(path)]).stdout
    info = json.loads(out)
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    duration = float(info["format"].get("duration") or 0)
    width = height = 0
    if v:
        width, height = int(v["width"]), int(v["height"])
        # iPhone clips carry rotation metadata; ffmpeg auto-rotates, so swap dims
        rot = 0
        for sd in v.get("side_data_list", []) or []:
            if "rotation" in sd:
                rot = int(float(sd["rotation"]))
        rot = rot or int(float(v.get("tags", {}).get("rotate", 0) or 0))
        if abs(rot) % 180 == 90:
            width, height = height, width
    return {"duration": duration, "width": width, "height": height,
            "has_audio": a is not None, "has_video": v is not None}


def extract_audio(src: str | Path, dst: str | Path, start: float | None = None,
                  duration: float | None = None, rate: int = 16000) -> Path:
    cmd = ["ffmpeg", "-y", "-v", "error"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-vn", "-ac", "1", "-ar", str(rate), "-c:a", "pcm_s16le", str(dst)]
    run(cmd)
    return Path(dst)


def read_pcm(src: str | Path, rate: int, start: float | None = None,
             duration: float | None = None) -> np.ndarray:
    """Decode mono float32 audio straight into memory."""
    cmd = ["ffmpeg", "-v", "error"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-vn", "-ac", "1", "-ar", str(rate), "-f", "f32le", "-"]
    return np.frombuffer(run(cmd).stdout, dtype=np.float32)


def read_frames(src: str | Path, start: float, duration: float, fps: float,
                width: int, height: int) -> np.ndarray:
    """Return gray frames (N, H, W) uint8, scaled to width x height."""
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-i", str(src),
           "-t", f"{duration:.3f}", "-vf", f"fps={fps},scale={width}:{height},format=gray",
           "-f", "rawvideo", "-"]
    buf = run(cmd).stdout
    n = len(buf) // (width * height)
    return np.frombuffer(buf[: n * width * height], dtype=np.uint8).reshape(n, height, width)


def read_frame_bgr(src: str | Path, t: float, width: int, height: int) -> np.ndarray | None:
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(src), "-frames:v", "1",
           "-vf", f"scale={width}:{height}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    try:
        buf = run(cmd).stdout
    except RuntimeError:
        return None
    if len(buf) < width * height * 3:
        return None
    return np.frombuffer(buf[: width * height * 3], dtype=np.uint8).reshape(height, width, 3)


@lru_cache(maxsize=1)
def has_nvenc() -> bool:
    try:
        run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=256x256:d=0.2",
             "-c:v", "h264_nvenc", "-f", "null", "-"])
        return True
    except Exception:
        return False
