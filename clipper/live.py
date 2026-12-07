"""OBS live auto-clipper.

While you are live (or recording) in OBS, every few minutes it reads the newest part of
the recording that OBS is writing, transcribes it, asks the AI whether there is a strong
Short in it, and renders it. Pressing your OBS "Save Replay" hotkey also turns that replay
into a Short. Talks to OBS through its built-in WebSocket server (OBS 28+).
"""
from __future__ import annotations

import json
import threading
import time
import traceback
from pathlib import Path

from . import ai, config, media, pipeline, transcribe, youtube

VIDEO_EXT = {".mkv", ".mp4", ".mov", ".flv", ".ts", ".m4v"}


def _obs_password() -> str:
    """Use config.yaml's password, else read it from OBS's own WebSocket settings (same PC)."""
    pw = config.get("obs.password", "") or ""
    if pw:
        return pw
    try:
        import os
        f = Path(os.environ["APPDATA"]) / "obs-studio/plugin_config/obs-websocket/config.json"
        cfg = json.loads(f.read_text(encoding="utf-8"))
        return cfg.get("server_password", "") if cfg.get("auth_required", True) else ""
    except Exception:
        return ""


CAMERA_KINDS = {"dshow_input", "av_capture_input", "av_capture_input_v2", "v4l2_input",
                "macos-avcapture", "macos-avcapture-fast"}


def detect_face_region(req) -> tuple[list[int] | None, int, str]:
    """Find the webcam in OBS's current scene and return ([x, y, w, h] in canvas pixels,
    canvas width, source name). Returns (None, width, "") if there is no visible camera."""
    v = req.get_video_settings()
    scene = req.get_current_program_scene().scene_name
    for it in req.get_scene_item_list(scene).scene_items:
        if it.get("inputKind") not in CAMERA_KINDS or not it.get("sceneItemEnabled"):
            continue
        t = req.get_scene_item_transform(scene, it["sceneItemId"]).scene_item_transform
        sw = t["sourceWidth"] - t["cropLeft"] - t["cropRight"]
        sh = t["sourceHeight"] - t["cropTop"] - t["cropBottom"]
        if sw <= 0 or sh <= 0:       # camera (re)connecting: OBS reports 0x0, assume 16:9
            sw, sh = 1920, 1080
        if t["boundsType"] != "OBS_BOUNDS_NONE" and t["boundsWidth"] > 0 and t["boundsHeight"] > 0:
            box_w, box_h = t["boundsWidth"], t["boundsHeight"]
            k = {"OBS_BOUNDS_SCALE_INNER": min(box_w / sw, box_h / sh),
                 "OBS_BOUNDS_SCALE_OUTER": max(box_w / sw, box_h / sh)}.get(t["boundsType"])
            w, h = (sw * k, sh * k) if k else (box_w, box_h)
        else:
            w, h = t["width"], t["height"]
            box_w, box_h = w, h
        a = t["alignment"]                               # 1 left, 2 right, 4 top, 8 bottom, 0 centre
        x = t["positionX"] - (box_w if a & 2 else 0 if a & 1 else box_w / 2)
        y = t["positionY"] - (box_h if a & 8 else 0 if a & 4 else box_h / 2)
        ba = t.get("boundsAlignment", 0)                 # where the picture sits inside its bounds box
        x += 0 if ba & 1 else (box_w - w) if ba & 2 else (box_w - w) / 2
        y += 0 if ba & 4 else (box_h - h) if ba & 8 else (box_h - h) / 2
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(v.base_width, x + w), min(v.base_height, y + h)
        if x1 - x0 > 40 and y1 - y0 > 40:
            return [int(x0), int(y0), int(x1 - x0), int(y1 - y0)], v.base_width, it["sourceName"]
    return None, v.base_width, ""


class LiveClipper:
    def __init__(self):
        self.thread: threading.Thread | None = None
        self.stop_flag = threading.Event()
        self.state = {"running": False, "connected": False, "streaming": False,
                      "recording": False, "file": None, "job_id": None,
                      "last_check": None, "next_check": None, "log": []}
        self.face = {"face_region": None, "canvas_w": 1920}
        self.req = None

    def _face_fields(self) -> dict:
        """face_region from config.yaml if you set one, else the webcam found in the OBS scene."""
        manual = config.get("obs.face_region") or None
        return {"face_region": manual, "canvas_w": 1920} if manual else dict(self.face)

    def _refresh_face(self, req):
        try:
            region, cw, name = detect_face_region(req)
        except Exception as e:
            self.log(f"Couldn't read the OBS scene ({e.__class__.__name__}); no webcam band")
            return
        self.face = {"face_region": region, "canvas_w": cw}
        self.log(f"Webcam '{name}' found at {region}" if region else
                 "No webcam in the current OBS scene - Shorts will be screen-only")

    # -------------------------------------------------------------- control
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_flag.clear()
        self.thread = threading.Thread(target=self._run, daemon=True, name="obs-live")
        self.thread.start()

    def stop(self):
        self.stop_flag.set()

    def log(self, msg: str):
        print(f"[live] {msg}")
        self.state["log"] = (self.state["log"] + [time.strftime("%H:%M:%S ") + msg])[-40:]

    # -------------------------------------------------------------- main loop
    def _run(self):
        import obsws_python as obs

        self.state["running"] = True
        req = events = None
        rec_started = None
        last_check = 0.0
        try:
            while not self.stop_flag.is_set():
                if req is None:
                    try:
                        kw = dict(host=config.get("obs.host", "localhost"), port=int(config.get("obs.port", 4455)),
                                  password=_obs_password(), timeout=5)
                        req = obs.ReqClient(**kw)
                        self.req = req
                        events = obs.EventClient(**kw)
                        events.callback.register(self._on_replay_buffer_saved)
                        self.state["connected"] = True
                        self.log("Connected to OBS")
                        self._refresh_face(req)
                    except Exception as e:
                        self.state["connected"] = False
                        self.log(f"Can't reach OBS ({e.__class__.__name__}). Is OBS open with WebSocket enabled? Retrying…")
                        req = events = None
                        self.stop_flag.wait(15)
                        continue
                try:
                    stream = req.get_stream_status()
                    rec = req.get_record_status()
                except Exception as e:
                    self.log(f"Lost OBS connection: {e}")
                    req = events = None
                    self.state["connected"] = False
                    continue

                self.state["streaming"] = bool(stream.output_active)
                if stream.output_active and not rec.output_active and config.get("obs.auto_start_recording", True):
                    self.log("You are live but not recording — starting OBS recording so I can clip it")
                    req.start_record()
                    time.sleep(3)
                    rec = req.get_record_status()

                if rec.output_active and not self.state["recording"]:
                    rec_started = time.time() - rec.output_duration / 1000
                    self._on_record_start(req, rec_started)
                    last_check = time.time()
                elif not rec.output_active and self.state["recording"]:
                    self.log("Recording stopped — final check of the last minutes")
                    self.state["recording"] = False
                    self._check(final=True)
                    pipeline.update(self.state["job_id"], status="done", progress=1.0,
                                    message="Live session finished")

                every = float(config.get("obs.check_every_minutes", 4)) * 60
                if self.state["recording"]:
                    self.state["next_check"] = last_check + every
                    if time.time() - last_check >= every:
                        last_check = time.time()
                        self._check(elapsed=rec.output_duration / 1000)
                self.stop_flag.wait(10)
        except Exception:
            self.log("Live clipper crashed: " + traceback.format_exc()[-400:])
        finally:
            if self.state.get("recording") and self.state.get("job_id"):
                pipeline.update(self.state["job_id"], status="done", message="Live auto-clip stopped")
            self.state.update(running=False, connected=False, recording=False)
            for c in (events, req):
                try:
                    c and c.disconnect()
                except Exception:
                    pass

    # -------------------------------------------------------------- events
    def _on_record_start(self, req, started: float):
        self._refresh_face(req)                  # the scene may have changed since we connected
        folder = Path(req.get_record_directory().record_directory)
        file = None
        for _ in range(10):
            files = [p for p in folder.glob("*") if p.suffix.lower() in VIDEO_EXT
                     and p.stat().st_mtime >= started - 30]
            if files:
                file = max(files, key=lambda p: p.stat().st_ctime)
                break
            time.sleep(1)
        if not file:
            self.log(f"Recording started but I can't find the file in {folder}")
            return
        if file.suffix.lower() == ".mp4":   # hybrid/fragmented MP4 is readable while recording; plain MP4 isn't
            time.sleep(8)
            try:
                media.probe(str(file))
            except Exception:
                self.log("⚠ I can't read this recording while it's being written (plain MP4). "
                         "Set OBS > Settings > Output > Recording Format to Hybrid MP4 or MKV.")
        job = pipeline.create_job(str(file), kind="live", notes="Live stream")
        job.update(status="live", message="Watching live recording", **self._face_fields())
        pipeline.save(job)
        self.state.update(recording=True, file=str(file), job_id=job["id"])
        self.log(f"Recording → {file.name}. Checking for Shorts every {config.get('obs.check_every_minutes', 4)} min")

    def _on_replay_buffer_saved(self, data):
        path = getattr(data, "saved_replay_path", None)
        if not path:
            return
        self.log(f"Replay saved ({Path(path).name}) — making a Short from it")
        job = pipeline.create_job(path, kind="replay", num_clips=1, notes="Moment I marked with the replay hotkey")
        job.update(self._face_fields())
        pipeline.save(job)
        pipeline.enqueue("process", job["id"])

    # -------------------------------------------------------------- clipping
    def _check(self, elapsed: float | None = None, final: bool = False):
        job_id = self.state["job_id"]
        if not job_id:
            return
        try:
            job = pipeline.load(job_id)
            if not job.get("face_region") and self.req is not None and not config.get("obs.face_region"):
                self._refresh_face(self.req)          # webcam wasn't ready at the start? look again
                if self.face.get("face_region"):
                    job = pipeline.update(job_id, **self._face_fields())
            file = job["screen_path"]
            if elapsed is None:
                elapsed = media.probe(file)["duration"]
            end = max(0.0, elapsed - (0 if final else 8))     # stay behind what OBS is writing
            look = float(config.get("obs.lookback_minutes", 6)) * 60
            start = max(0.0, end - look)
            if end - start < 45:
                return
            self.state["last_check"] = time.time()
            pipeline.update(job_id, message=f"Analysing {start/60:.0f}–{end/60:.0f} min")
            if "screen_info" not in job:
                info = media.probe(file)
                job = pipeline.update(job_id, screen_info=info)

            jdir = pipeline.job_path(job_id).parent
            wav = jdir / "live_window.wav"
            media.extract_audio(file, wav, start, end - start)
            segs = transcribe.clean(transcribe.transcribe(wav, offset=start))
            wav.unlink(missing_ok=True)

            # keep one growing transcript (used when you edit/re-render a clip)
            tfile = jdir / "transcript.json"
            allsegs = json.loads(tfile.read_text(encoding="utf-8")) if tfile.exists() else []
            allsegs = [s for s in allsegs if s["end"] <= start] + segs
            tfile.write_text(json.dumps(allsegs, ensure_ascii=False), encoding="utf-8")

            min_s = int(config.get("clips.min_seconds", 30))
            max_s = int(config.get("clips.max_seconds", 60))
            # ask for scored candidates and filter here: telling the model "return none below N"
            # makes it too cautious, and this way the log can say what the best moment scored
            min_score = int(config.get("obs.min_score", 7))
            cands = ai.pick_moments(segs, 2, min_s, max_s, "This is a LIVE stream segment.")
            picks = [p for p in cands if p.get("score", 0) >= min_score]
            best = max(cands, key=lambda p: p.get("score", 0)) if cands else None
            job = pipeline.load(job_id)
            new = []
            for p in picks:
                s, e = pipeline.snap(p, segs, min_s, max_s)
                e = min(e, end)                          # don't run past what OBS has written
                if e - s < min_s - 3 or any(s < c["end"] and e > c["start"] for c in job["clips"] + new):
                    continue
                new.append({**p, "start": s, "end": e, "n": len(job["clips"]) + len(new) + 1,
                            "status": "rendering"})
            if not new:
                why = (f" (best: {best['score']}/10 “{best['title']}”, need {min_score})" if best else
                       " (nothing Short-worthy)")
                self.log(f"Checked {start/60:.0f}–{end/60:.0f} min: no Short yet{why}")
                pipeline.update(job_id, message="Watching live recording")
                return
            pipeline.build_captions(new, segs, jdir / "roman_cache.json")
            job["clips"] += new
            pipeline.save(job)
            for c in new:
                job = pipeline.load(job_id)
                clip = next(x for x in job["clips"] if x["n"] == c["n"])
                pipeline.render_one(job, clip)
                clip["status"] = "ready"
                pipeline.update_clip(job_id, clip["n"], **clip)
                self.log(f"New Short: “{clip['title']}” (score {clip['score']})")
                if config.get("obs.auto_upload_private") and youtube.is_connected():
                    vid = youtube.upload(jdir / clip["file"], clip["title"], clip["description"], clip["tags"])
                    pipeline.update_clip(job_id, clip["n"], status="uploaded", youtube_id=vid)
                    self.log(f"Uploaded as private: https://youtu.be/{vid}")
            pipeline.update(job_id, message="Watching live recording")
        except Exception as e:
            traceback.print_exc()
            self.log(f"Check failed: {e}")


live = LiveClipper()
