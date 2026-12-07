"""Job store + the full pipeline: sync -> transcribe -> pick moments -> captions -> render."""
from __future__ import annotations

import json
import queue
import threading
import time
import traceback
import uuid
from pathlib import Path

from . import ai, captions, config, media, render, sync, transcribe

_lock = threading.RLock()
_queue: "queue.Queue[tuple]" = queue.Queue()


# ------------------------------------------------------------------ store

def jobs_dir() -> Path:
    d = config.data_dir() / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def job_path(job_id: str) -> Path:
    return jobs_dir() / job_id / "job.json"


def load(job_id: str) -> dict:
    with _lock:
        return json.loads(job_path(job_id).read_text(encoding="utf-8"))


def save(job: dict) -> None:
    with _lock:
        p = job_path(job["id"])
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
        for attempt in range(20):       # Windows: the rename fails while something is reading job.json
            try:
                tmp.replace(p)
                break
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.05)


def update(job_id: str, **fields) -> dict:
    with _lock:
        job = load(job_id)
        job.update(fields)
        save(job)
        return job


def update_clip(job_id: str, n: int, /, **fields) -> dict:
    with _lock:
        job = load(job_id)
        clip = next(c for c in job["clips"] if c["n"] == n)
        clip.update(fields)
        save(job)
        return clip


def list_jobs() -> list[dict]:
    out = []
    for p in jobs_dir().glob("*/job.json"):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            pass
    return sorted(out, key=lambda j: j.get("created", 0), reverse=True)


def create_job(screen_path: str, face_paths: list[str] | str | None = None, notes: str = "",
               num_clips: int | None = None, kind: str = "video") -> dict:
    if isinstance(face_paths, str):
        face_paths = [face_paths]
    job = {
        "id": time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4],
        "created": time.time(), "kind": kind,
        "screen_path": screen_path, "face_paths": [f for f in (face_paths or []) if f],
        "notes": notes, "num_clips": num_clips,
        "status": "queued", "progress": 0.0, "message": "Waiting in queue",
        "clips": [],
    }
    save(job)
    return job


# ------------------------------------------------------------------ worker

def enqueue(fn_name: str, *args) -> None:
    _queue.put((fn_name, args))


def start_worker() -> None:
    # recover from the app being closed mid-way
    for job in list_jobs():
        if job["status"] in ("queued", "running") and job["kind"] != "live":
            update(job["id"], status="queued", message="Resuming after restart", progress=0)
            enqueue("process", job["id"])
        elif job["status"] in ("live", "queued", "running"):
            update(job["id"], status="done", message="Live session ended")
        for c in job.get("clips", []):
            if c.get("status") in ("rendering", "uploading"):
                update_clip(job["id"], c["n"], status="error" if not c.get("file") else "ready",
                            error="Interrupted when the app closed — press Save to re-render" if c["status"] == "rendering" else "Upload interrupted — press Upload again")
    threading.Thread(target=_worker, daemon=True, name="clipper-worker").start()


def _worker() -> None:
    funcs = {"process": process_job, "rerender": rerender_clip}
    while True:
        name, args = _queue.get()
        try:
            funcs[name](*args)
        except Exception as e:
            traceback.print_exc()
            if name == "process":
                update(args[0], status="error", message=str(e)[:600])
            elif name == "rerender":
                update_clip(args[0], args[1], status="error", error=str(e)[:600])


# ------------------------------------------------------------------ steps

def snap(clip: dict, segments: list[dict], min_s: float, max_s: float) -> tuple[float, float]:
    """Move clip edges onto word boundaries and enforce the length limits."""
    words = [w for s in segments for w in s["words"]]
    if not words:
        return clip["start"], clip["end"]
    # only nudge edges onto nearby word boundaries (never jump across a long silence)
    starts = [w for w in words if clip["start"] - 0.6 <= w["start"] <= clip["start"] + 2.5]
    start = min(starts, key=lambda w: abs(w["start"] - clip["start"]))["start"] if starts else clip["start"]
    ends = [w for w in words if max(start, clip["end"] - 3) < w["end"] <= clip["end"] + 0.8]
    end = min(ends, key=lambda w: abs(w["end"] - clip["end"]))["end"] if ends else clip["end"]
    if end - start > max_s:
        inside = [w for w in words if start + min_s <= w["end"] <= start + max_s - 0.4]
        end = inside[-1]["end"] if inside else start + max_s - 0.4
    if end - start < min_s:
        later = [w for w in words if start + min_s <= w["end"] <= start + max_s - 0.4]
        end = later[0]["end"] if later else start + min_s
    return max(0.0, round(start - 0.15, 2)), round(end + 0.35, 2)


def build_captions(clips: list[dict], segments: list[dict], cache_file: Path | None = None) -> None:
    """Fill clip["captions"] with Hinglish word-timed lines. Words converted before
    (cache keyed by their start time) are reused; the rest go to the AI in one call."""
    per_line = int(config.get("captions.words_per_line", 3))
    cache = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file and cache_file.exists() else {}
    key = lambda w: f"{w['abs']:.2f}"
    todo, todo_lines = [], []
    for c in clips:
        lines = captions.group_lines(captions.clip_words(segments, c["start"], c["end"]), per_line)
        c["captions"] = lines
        for line in lines:
            if not all(key(w) in cache for w in line):
                todo.append(line)
                todo_lines.append([w["word"] for w in line])
    for line, words in zip(todo, ai.romanize(todo_lines)):
        if len(words) == len(line):
            for w, r in zip(line, words):
                cache[key(w)] = r
        else:   # word count changed: keep the whole line under its first word
            cache[key(line[0])] = " ".join(words)
            for w in line[1:]:
                cache[key(w)] = ""
    for c in clips:
        texts = [[t for w in line for t in cache.get(key(w), w["word"]).split()] for line in c["captions"]]
        c["captions"] = captions.apply_text(c["captions"], texts)
    if cache_file:
        cache_file.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")


def usable_faces(job: dict) -> list[dict]:
    return [f for f in job.get("faces", []) if f.get("ok")]


def face_for(job: dict, start: float, end: float) -> int | None:
    """Index (into job["faces"]) of the iPhone clip that fully covers [start, end] in OBS time."""
    for i, f in enumerate(job.get("faces", [])):
        if not f.get("ok"):
            continue
        if start + f["offset"] >= -0.05 and end + f["offset"] <= f["info"]["duration"] + 0.3:
            return i
    return None


def facecam_ranges(job: dict) -> list[tuple[float, float]]:
    return sorted((max(0.0, -f["offset"]), -f["offset"] + f["info"]["duration"]) for f in usable_faces(job))


def render_one(job: dict, clip: dict) -> None:
    out_dir = job_path(job["id"]).parent
    fi = clip.get("face")
    face = job["faces"][fi] if fi is not None and fi < len(job.get("faces", [])) else None
    if face is not None:  # the iPhone clip must still cover this (possibly trimmed) clip
        off = clip.get("offset", face["offset"])
        if clip["start"] + off < -0.05 or clip["end"] + off > face["info"]["duration"] + 0.3:
            face = None
    if face is None and job.get("faces"):
        fi = face_for(job, clip["start"], clip["end"])
        if fi is not None:
            face = job["faces"][fi]
            clip["face"] = fi
            clip["offset"] = face["offset"]
    face_region = job.get("face_region") or None
    top_h, _ = render.layout_heights(bool(face or face_region))
    ass = out_dir / f"clip{clip['n']:02d}.ass"
    banner = "" if (face or face_region) else clip.get("title", "")
    captions.write_ass(clip.get("captions", []), ass, top_h, banner, clip["end"] - clip["start"],
                       face_bottom=render.face_on_bottom(bool(face or face_region)))
    out = out_dir / f"clip{clip['n']:02d}.mp4"
    render.render_clip(screen_path=job["screen_path"], start=clip["start"], end=clip["end"],
                       ass_name=ass.name, out_path=out,
                       face_path=face["path"] if face else None,
                       face_offset=clip.get("offset", face["offset"]) if face else 0.0,
                       face_region=face_region, canvas_w=job.get("canvas_w", 1920),
                       top_h=top_h, screen_info=job["screen_info"],
                       face_info=face["info"] if face else None)
    clip["file"] = out.name
    clip["rendered_at"] = time.time()


def process_job(job_id: str) -> None:
    job = update(job_id, status="running", progress=0.01, message="Reading videos")
    jdir = job_path(job_id).parent
    screen_info = media.probe(job["screen_path"])
    job = update(job_id, screen_info=screen_info)

    face_paths = job.get("face_paths") or ([job["face_path"]] if job.get("face_path") else [])
    if face_paths:
        update(job_id, message=f"Syncing {len(face_paths)} iPhone video(s) with OBS audio", progress=0.03)
        faces = []
        for fp, (offset, conf) in zip(face_paths, sync.multi_offsets(job["screen_path"], face_paths)):
            info = media.probe(fp)
            verified = sync.verify(job["screen_path"], fp, offset, info["duration"])
            faces.append({"path": fp, "info": info, "offset": round(offset, 3), "confidence": round(conf, 2),
                          "verified": verified, "ok": verified or conf >= 3})
            print(f"[sync] {Path(fp).name}: offset={offset:.3f}s confidence={conf:.1f} verified={verified}")
        job = update(job_id, faces=faces)

    update(job_id, message="Transcribing speech (GPU)", progress=0.06)
    segments = transcribe.transcribe_cached(  # always on OBS time so clips line up
        job["screen_path"], jdir,
        progress=lambda p: update(job_id, progress=round(0.06 + 0.5 * p, 3)))

    update(job_id, message="AI is picking the best moments", progress=0.58)
    min_s = int(config.get("clips.min_seconds", 30))
    max_s = int(config.get("clips.max_seconds", 60))
    if screen_info["duration"] < min_s + 2:          # short replay-buffer saves
        min_s, max_s = max(5, int(screen_info["duration"] * 0.6)), int(screen_info["duration"])
    count = job.get("num_clips") or max(1, min(int(config.get("clips.max_clips", 12)),
                                               round(screen_info["duration"] / 600 * float(config.get("clips.per_10_minutes", 1.5)))))
    notes = job.get("notes", "")
    ranges = facecam_ranges(job)
    if ranges:
        notes += ("\nThe face camera was only recording during these time ranges (seconds): "
                  + ", ".join(f"{a:.0f}-{b:.0f}" for a, b in ranges)
                  + ". Strongly prefer moments fully inside them (those Shorts show the creator's face).")
    picks = ai.pick_moments(segments, count, min_s, max_s, notes.strip())

    clips = []
    for p in picks:
        start, end = snap(p, segments, min_s, max_s)
        if any(start < c["end"] and end > c["start"] for c in clips):
            continue   # overlaps a better clip
        clips.append({**p, "start": start, "end": end})
    clips.sort(key=lambda c: c["start"])
    for i, c in enumerate(clips, 1):
        c.update(n=i, status="rendering")
        fi = face_for(job, c["start"], c["end"])
        if fi is not None:
            f = job["faces"][fi]
            c["face"] = fi
            c["offset"] = round(sync.local_offset(job["screen_path"], f["path"],
                                                  (c["start"] + c["end"]) / 2, f["offset"]), 3)

    update(job_id, message="Writing Hinglish captions", progress=0.65)
    build_captions(clips, segments, jdir / "roman_cache.json")
    job = update(job_id, clips=clips)

    for i, c in enumerate(clips):
        update(job_id, message=f"Rendering Short {i + 1} of {len(clips)}", progress=round(0.7 + 0.3 * i / len(clips), 3))
        job = load(job_id)
        clip = next(x for x in job["clips"] if x["n"] == c["n"])
        try:
            render_one(job, clip)
            clip["status"] = "ready"
        except Exception as e:
            traceback.print_exc()
            clip.update(status="error", error=str(e)[:600])
        update_clip(job_id, clip["n"], **clip)
    update(job_id, status="done", progress=1.0, message=f"{len(clips)} Shorts ready to review")


def rerender_clip(job_id: str, n: int, recaption: bool = False) -> None:
    job = load(job_id)
    clip = next(c for c in job["clips"] if c["n"] == n)
    if recaption:
        segments = transcribe.clean(json.loads((job_path(job_id).parent / "transcript.json").read_text(encoding="utf-8")))
        build_captions([clip], segments, job_path(job_id).parent / "roman_cache.json")
    render_one(job, clip)
    clip["status"] = "ready"
    clip.pop("error", None)
    update_clip(job_id, n, **clip)
