"""AI Clipper — local web app. Run:  .venv\\Scripts\\python app.py   then open http://localhost:8765"""
from __future__ import annotations

import os
import shutil
import string
import threading
import time
import traceback
import webbrowser
from pathlib import Path

import uvicorn
from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse

from clipper import captions, config, llm, pipeline, youtube
from clipper.live import live

ROOT = Path(__file__).resolve().parent
VIDEO_EXT = {".mp4", ".mkv", ".mov", ".m4v", ".flv", ".ts", ".webm", ".avi"}
app = FastAPI(title="AI Clipper")


@app.get("/")
def index():
    return FileResponse(ROOT / "web" / "index.html", headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ status

@app.get("/api/status")
def status():
    return {"youtube_connected": youtube.is_connected(), "live": live.state,
            "ai": dict(zip(("provider", "model"), llm.current())),
            "obs_config": {"host": config.get("obs.host"), "port": config.get("obs.port")}}


@app.post("/api/youtube/connect")
def youtube_connect():
    try:
        return {"channel": youtube.channel_name()}   # opens Google sign-in in your browser the first time
    except Exception as e:
        raise HTTPException(400, str(e))


# ------------------------------------------------------------------ file browser

@app.get("/api/browse")
def browse(path: str = ""):
    if not path:
        drives = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
        home = Path.home()
        quick = [str(p) for p in (home / "Videos", home / "Desktop", home / "Downloads") if p.exists()]
        return {"path": "", "parent": None, "dirs": quick + drives, "files": []}
    p = Path(path)
    if not p.is_dir():
        raise HTTPException(404, "Folder not found")
    dirs, files = [], []
    try:
        for c in sorted(p.iterdir(), key=lambda c: c.name.lower()):
            if c.name.startswith(("$", ".")):
                continue
            if c.is_dir():
                dirs.append(str(c))
            elif c.suffix.lower() in VIDEO_EXT:
                files.append({"path": str(c), "name": c.name, "size_mb": round(c.stat().st_size / 1e6),
                              "mtime": c.stat().st_mtime})
    except PermissionError:
        pass
    parent = str(p.parent) if p.parent != p else ""
    return {"path": str(p), "parent": parent, "dirs": dirs, "files": files}


# ------------------------------------------------------------------ jobs

@app.get("/api/jobs")
def jobs():
    return pipeline.list_jobs()


@app.post("/api/jobs")
def new_job(body: dict = Body(...)):
    screen = (body.get("screen_path") or "").strip().strip('"')
    raw = body.get("face_paths") or body.get("face_path") or ""
    faces = [f.strip().strip('"') for f in (raw if isinstance(raw, list) else raw.splitlines()) if f.strip()]
    if not screen or not Path(screen).is_file():
        raise HTTPException(400, "Pick your OBS screen recording file")
    for f in faces:
        if not Path(f).is_file():
            raise HTTPException(400, f"iPhone video not found: {f}")
    job = pipeline.create_job(screen, faces, body.get("notes", ""), body.get("num_clips") or None)
    pipeline.enqueue("process", job["id"])
    return job


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    try:
        return pipeline.load(job_id)
    except FileNotFoundError:
        raise HTTPException(404)


@app.post("/api/jobs/{job_id}/retry")
def retry(job_id: str):
    pipeline.update(job_id, status="queued", message="Waiting in queue", progress=0)
    pipeline.enqueue("process", job_id)
    return {"ok": True}


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str):
    d = pipeline.job_path(job_id).parent
    if d.parent != pipeline.jobs_dir() or not d.exists():
        raise HTTPException(404)
    shutil.rmtree(d)      # only deletes the clipper's own copy (clips/transcript), never your source videos
    return {"ok": True}


@app.get("/media/{job_id}/{name}")
def media_file(job_id: str, name: str):
    f = pipeline.job_path(job_id).parent / Path(name).name
    if not f.exists():
        raise HTTPException(404)
    return FileResponse(f, media_type="video/mp4")


# ------------------------------------------------------------------ clips

@app.put("/api/jobs/{job_id}/clips/{n}")
def edit_clip(job_id: str, n: int, body: dict = Body(...)):
    job = pipeline.load(job_id)
    clip = next((c for c in job["clips"] if c["n"] == n), None)
    if not clip:
        raise HTTPException(404)
    fields = {k: body[k] for k in ("title", "description", "tags") if k in body}
    rerender = recaption = False
    if "start" in body and "end" in body:
        s, e = float(body["start"]), float(body["end"])
        if e - s < 5:
            raise HTTPException(400, "Clip is too short")
        if abs(s - clip["start"]) > 0.05 or abs(e - clip["end"]) > 0.05:
            fields.update(start=s, end=e)
            rerender = recaption = True
    if "captions_text" in body:
        rows = [r.split() for r in body["captions_text"].splitlines() if r.strip()]
        old = clip.get("captions", [])
        if rows != [[w["word"] for w in l] for l in old]:
            fixed = captions.apply_text(old, rows + [[w["word"] for w in l] for l in old[len(rows):]])
            fields["captions"] = fixed
            rerender = True
    if fields.get("title") and clip.get("face") is None and not job.get("face_region") and fields["title"] != clip.get("title"):
        rerender = True      # screen-only Shorts show the title as a banner
    if rerender:
        fields["status"] = "rendering"
    clip = pipeline.update_clip(job_id, n, **fields)
    if rerender:
        pipeline.enqueue("rerender", job_id, n, recaption)
    if clip.get("youtube_id") and any(k in fields for k in ("title", "description", "tags")):
        try:
            youtube.update_metadata(clip["youtube_id"], clip["title"], clip["description"], clip["tags"])
        except Exception as e:
            raise HTTPException(400, f"Saved here, but YouTube update failed: {e}")
    return clip


@app.post("/api/jobs/{job_id}/clips/{n}/reject")
def reject(job_id: str, n: int, body: dict = Body(default={})):
    return pipeline.update_clip(job_id, n, rejected=not body.get("undo", False))


def _safe(fn, *a, **kw):
    """Progress bookkeeping must never abort an upload."""
    try:
        fn(*a, **kw)
    except Exception:
        pass


@app.post("/api/jobs/{job_id}/clips/{n}/upload")
def upload(job_id: str, n: int):
    job = pipeline.load(job_id)
    clip = next(c for c in job["clips"] if c["n"] == n)
    if clip.get("youtube_id"):
        return clip
    f = pipeline.job_path(job_id).parent / clip["file"]

    def work():
        try:
            pipeline.update_clip(job_id, n, upload_progress=0.0, status="uploading")
            vid = youtube.upload(f, clip["title"], clip["description"], clip.get("tags", []),
                                 progress=lambda p: _safe(pipeline.update_clip, job_id, n, upload_progress=round(p, 2)))
            pipeline.update_clip(job_id, n, status="uploaded", youtube_id=vid, privacy="private", upload_progress=1.0)
        except Exception as e:
            traceback.print_exc()
            pipeline.update_clip(job_id, n, status="ready", error=f"Upload failed: {e}")

    threading.Thread(target=work, daemon=True).start()
    return pipeline.update_clip(job_id, n, status="uploading", error=None)


@app.post("/api/jobs/{job_id}/clips/{n}/publish")
def publish(job_id: str, n: int, body: dict = Body(default={})):
    clip = next(c for c in pipeline.load(job_id)["clips"] if c["n"] == n)
    if not clip.get("youtube_id"):
        raise HTTPException(400, "Upload it first")
    publish_at = body.get("publish_at") or None
    privacy = body.get("privacy", "public")
    try:
        youtube.set_privacy(clip["youtube_id"], privacy, publish_at)
    except Exception as e:
        raise HTTPException(400, str(e))
    return pipeline.update_clip(job_id, n, privacy="scheduled" if publish_at else privacy,
                                publish_at=publish_at)


# ------------------------------------------------------------------ AI settings
# Keys travel only browser -> this local app (127.0.0.1) -> .env. They are never sent back to the page.

def _ai_settings() -> dict:
    provider, model = llm.current()
    return {
        "provider": provider, "model": model,
        "providers": [{"id": pid, "label": p["label"], "needs_key": bool(p["key_env"]),
                       "key_hint": llm.key_hint(pid), "key_url": p["key_url"],
                       "model": str(config.get(f"{pid}.model", "") or p["default_model"])}
                      for pid, p in llm.PROVIDERS.items()],
        "ollama_host": llm.ollama_host(),
    }


@app.get("/api/ai/settings")
def ai_settings():
    return _ai_settings()


@app.post("/api/ai/settings")
def ai_save(body: dict = Body(...)):
    pid = body.get("provider")
    if pid not in llm.PROVIDERS:
        raise HTTPException(400, "Unknown provider")
    if body.get("remove_key"):
        llm.save_key(pid, None)
    elif (body.get("key") or "").strip():
        llm.save_key(pid, body["key"].strip())
    if pid == "ollama" and body.get("ollama_host"):
        config.set_value("ollama.host", body["ollama_host"].strip())
    if body.get("model"):
        config.set_value(f"{pid}.model", body["model"].strip())
    if body.get("make_active", True):
        config.set_value("ai.provider", pid)
    return _ai_settings()


@app.post("/api/ai/models")
def ai_models(body: dict = Body(...)):
    pid = body.get("provider")
    if pid not in llm.PROVIDERS:
        raise HTTPException(400, "Unknown provider")
    try:
        models = llm.list_models(pid, (body.get("key") or "").strip() or None)
    except llm.AIError as e:
        raise HTTPException(400, str(e))
    out = {"models": models}
    if pid == "ollama":
        out.update(hardware=llm.hardware(), advice=llm.local_advice())
    return out


TEST_SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}, "reply": {"type": "string"}},
               "required": ["ok", "reply"], "additionalProperties": False}


@app.post("/api/ai/test")
def ai_test(body: dict = Body(...)):
    pid, model = body.get("provider"), (body.get("model") or "").strip()
    if pid not in llm.PROVIDERS:
        raise HTTPException(400, "Unknown provider")
    t = time.time()
    try:
        r = llm.ask_json("You are a test endpoint. Answer in JSON.",
                         "Set ok to true and reply with a friendly 4-word greeting in Hinglish (Roman script).",
                         TEST_SCHEMA, 2000, provider=pid, model=model or None,
                         key=(body.get("key") or "").strip() or None)
    except llm.AIError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, f"{e.__class__.__name__}: {str(e)[:300]}")
    return {"ok": bool(r.get("ok")), "reply": r.get("reply", ""), "seconds": round(time.time() - t, 1)}


# ------------------------------------------------------------------ first-run setup

@app.get("/api/setup/status")
def setup_status():
    from clipper import transcribe
    provider, model = llm.current()
    needs_key = bool(llm.PROVIDERS[provider]["key_env"])
    device, _, wmodel = transcribe.whisper_settings()
    secret = config.resolve(config.get("youtube.client_secret", "client_secret.json"))
    return {
        "ai": {"provider": provider, "label": llm.PROVIDERS[provider]["label"], "model": model,
               "ready": bool(model) and (not needs_key or bool(llm.read_key(provider)))},
        "youtube": {"secret": secret.exists(), "connected": youtube.is_connected()},
        "ffmpeg": bool(shutil.which("ffmpeg") and shutil.which("ffprobe")),
        "whisper": {"device": device, "model": wmodel},
        "hardware": llm.hardware(),
    }


@app.post("/api/setup/youtube-secret")
def setup_youtube_secret(body: dict = Body(...)):
    """Save the OAuth client file the user downloaded from Google Cloud (sent from the browser)."""
    import json as _json
    try:
        data = _json.loads(body.get("content") or "")
    except ValueError:
        raise HTTPException(400, "That file isn't valid JSON. Pick the file you downloaded from Google Cloud.")
    if "web" in data and "installed" not in data:
        raise HTTPException(400, "This is a 'Web application' client. Create an OAuth client of type "
                                 "'Desktop app' instead and download its JSON.")
    c = data.get("installed") or {}
    if not str(c.get("client_id", "")).endswith(".apps.googleusercontent.com") or not c.get("client_secret"):
        raise HTTPException(400, "This doesn't look like a Google OAuth client file (client_secret_….json).")
    secret = config.resolve(config.get("youtube.client_secret", "client_secret.json"))
    secret.write_text(_json.dumps(data), encoding="utf-8")
    token = config.resolve(config.get("youtube.token_file", "data/youtube_token.json"))
    if token.exists():           # a new client means the old sign-in no longer matches
        token.unlink()
    youtube.reset()
    return {"ok": True, "project": c.get("project_id", "")}


@app.post("/api/setup/obs-test")
def setup_obs_test():
    import obsws_python as obs
    from clipper import live as live_mod
    try:
        req = obs.ReqClient(host=config.get("obs.host", "localhost"), port=int(config.get("obs.port", 4455)),
                            password=live_mod._obs_password(), timeout=4)
    except Exception as e:
        msg = str(e)
        if "auth" in msg.lower():
            msg = "OBS asked for a password. Put it in config.yaml under obs: password, or turn off authentication."
        else:
            msg = ("Can't reach OBS. Open OBS, then Tools > WebSocket Server Settings > tick "
                   "'Enable WebSocket server' > Apply.")
        raise HTTPException(400, msg)
    try:
        ver = req.get_version().obs_version
        region, _, cam = live_mod.detect_face_region(req)
        scene = req.get_current_program_scene().scene_name
        rec = req.get_record_status().output_active
    finally:
        try:
            req.disconnect()
        except Exception:
            pass
    return {"version": ver, "scene": scene, "webcam": cam, "webcam_box": region, "recording": rec}


# ------------------------------------------------------------------ live

@app.post("/api/live/start")
def live_start():
    live.start()
    return live.state


@app.post("/api/live/stop")
def live_stop():
    live.stop()
    return live.state


if __name__ == "__main__":
    import sys
    pipeline.start_worker()
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8765
    if "--no-browser" not in sys.argv:
        threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
