"""Renders one 1080x1920 Short with FFmpeg: screen and face stacked (order set in config), captions burned in."""
from __future__ import annotations

from pathlib import Path

from . import config, framing, media

W, H = 1080, 1920


def _even(v: float) -> int:
    return int(v) // 2 * 2


def layout_heights(has_face: bool) -> tuple[int, int]:
    """(face band height, screen height). Without a face the band is a dark title strip."""
    ratio = float(config.get("layout.face_ratio", 0.30)) if has_face else 0.22
    band = _even(H * ratio)
    return band, H - band


def face_on_bottom(has_face: bool) -> bool:
    """Face band below the screen? (The screen-only title strip always stays on top.)"""
    return has_face and str(config.get("layout.face_position", "bottom")).lower() == "bottom"


def render_clip(*, screen_path: str, start: float, end: float, ass_name: str, out_path: Path,
                face_path: str | None = None, face_offset: float = 0.0,
                face_region: list[int] | None = None, canvas_w: int = 1920, top_h: int, screen_info: dict,
                face_info: dict | None = None) -> Path:
    """face_path: separate iPhone video (synced with face_offset), or
    face_region: [x,y,w,h] box inside the screen recording (OBS face-cam overlay), or neither
    (screen-only: a dark band on top is left for the title banner)."""
    dur = end - start
    screen_h = H - top_h
    fps = int(config.get("layout.fps", 30))
    sw, sh = screen_info["width"], screen_info["height"]

    region = None
    if face_region and len(face_region) == 4:
        k = sw / canvas_w        # OBS canvas coords -> recording pixels (if output is rescaled)
        region = [int(v * k) for v in face_region]
    sc = framing.screen_crop(screen_path, start, dur, sw, sh, W / screen_h,
                             config.get("layout.screen_mode", "smart"),
                             float(config.get("layout.screen_zoom", 1.0)), ignore=region)
    inputs = ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(Path(screen_path).resolve())]
    chains = []

    if config.get("layout.screen_mode") == "fit":
        chains.append(f"[0:v]split=2[sa][sb]")
        chains.append(f"[sa]crop={sc['w']}:{sc['h']}:(iw-{sc['w']})/2:(ih-{sc['h']})/2,"
                      f"scale={W}:{screen_h},boxblur=20:2,eq=brightness=-0.15[sbg]")
        chains.append(f"[sb]scale={W}:-2[sfg]")
        chains.append(f"[sbg][sfg]overlay=0:(H-h)/2,setsar=1[scr]")
    elif sc["w"] / sc["h"] > W / screen_h + 0.01:
        # wider than the slot (screen_zoom < 1): fit it and fill the gap with a blurred copy
        chains.append(f"[0:v]crop=w={sc['w']}:h={sc['h']}:x='{sc['x']}':y={sc['y']},split=2[sa][sb]")
        chains.append(f"[sa]scale=-2:{screen_h},crop={W}:{screen_h},boxblur=20:2,eq=brightness=-0.2[sbg]")
        chains.append(f"[sb]scale={W}:-2[sfg]")
        chains.append("[sbg][sfg]overlay=0:(H-h)/2,setsar=1[scr]")
    else:
        chains.append(f"[0:v]crop=w={sc['w']}:h={sc['h']}:x='{sc['x']}':y={sc['y']},"
                      f"scale={W}:{screen_h},setsar=1[scr]")

    audio = "[0:a]"
    if face_path and face_info:
        fx, fy, fw, fh = framing.face_crop(face_path, start + face_offset, dur,
                                           face_info["width"], face_info["height"], W / top_h)
        inputs += ["-ss", f"{start + face_offset:.3f}", "-t", f"{dur:.3f}", "-i", str(Path(face_path).resolve())]
        chains.append(f"[1:v]crop={fw}:{fh}:{fx}:{fy},scale={W}:{top_h},setsar=1[face]")
        if config.get("layout.audio_from") == "face" and face_info.get("has_audio"):
            audio = "[1:a]"
    elif region:
        rx, ry, rw, rh = region
        aspect = W / top_h
        cw, ch = (rw, rw / aspect) if rw / rh < aspect else (rh * aspect, rh)
        cx, cy = rx + (rw - cw) / 2, ry + (rh - ch) / 2
        chains[-1] = chains[-1].replace("[0:v]", "[s0]")
        chains.insert(0, "[0:v]split=2[s0][s1]")
        chains.append(f"[s1]crop={_even(cw)}:{_even(ch)}:{_even(cx)}:{_even(cy)},"
                      f"scale={W}:{top_h},setsar=1[face]")
    else:
        inputs += ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", f"color=c=0x101418:s={W}x{top_h}:r={fps}"]
        chains.append("[1:v]setsar=1[face]")

    order = "[scr][face]" if face_on_bottom(bool(face_path and face_info) or bool(face_region)) else "[face][scr]"
    chains.append(f"{order}vstack=inputs=2,fps={fps},ass={ass_name},format=yuv420p[v]")
    afilter = "loudnorm=I=-14:TP=-1.5:LRA=11," if config.get("layout.loudnorm", True) else ""
    chains.append(f"{audio}{afilter}aresample=48000[a]")

    enc = config.get("layout.encoder", "auto")
    if enc == "auto":
        enc = "h264_nvenc" if media.has_nvenc() else "libx264"
    venc = (["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0",
             "-maxrate", "16M", "-bufsize", "24M"] if enc == "h264_nvenc"
            else ["-c:v", "libx264", "-preset", "medium", "-crf", "20"])

    cmd = (["ffmpeg", "-y", "-v", "error"] + inputs +
           ["-filter_complex", ";".join(chains), "-map", "[v]", "-map", "[a]"] + venc +
           ["-profile:v", "high", "-c:a", "aac", "-b:a", "192k", "-t", f"{dur:.3f}",
            "-movflags", "+faststart", out_path.name])
    media.run(cmd, cwd=out_path.parent)
    return out_path
