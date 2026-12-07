"""YouTube upload (private), publish now, or schedule publish — via the YouTube Data API v3."""
from __future__ import annotations

import threading
from pathlib import Path

from . import config

SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube"]
_creds = None
_lock = threading.Lock()
_upload_lock = threading.Lock()     # one upload at a time (bandwidth + daily quota)


def _credentials():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    token = config.resolve(config.get("youtube.token_file", "data/youtube_token.json"))
    secret = config.resolve(config.get("youtube.client_secret", "client_secret.json"))
    creds = Credentials.from_authorized_user_file(str(token), SCOPES) if token.exists() else None
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception:       # sign-in expired/revoked (Testing-mode apps expire after 7 days): sign in again
            creds = None
    if not creds or not creds.valid:
        if not secret.exists():
            raise RuntimeError(f"YouTube not set up: put your OAuth file at {secret} (see README).")
        flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
        creds = flow.run_local_server(port=0, prompt="consent",
                                      success_message="AI Clipper is connected to YouTube. You can close this tab.")
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text(creds.to_json(), encoding="utf-8")
    return creds


def service():
    """A fresh API client per call: the underlying httplib2 connection is not thread-safe,
    so sharing one client between two uploads mixes up their requests."""
    global _creds
    import httplib2
    from google_auth_httplib2 import AuthorizedHttp
    from googleapiclient.discovery import build
    with _lock:
        if _creds is None or not _creds.valid:
            _creds = _credentials()
        creds = _creds
    raw = httplib2.Http(timeout=300)
    raw.redirect_codes = raw.redirect_codes - {308}   # 308 = "resume incomplete" in uploads, not a redirect
    http = AuthorizedHttp(creds, http=raw)
    return build("youtube", "v3", http=http, cache_discovery=False)


def reset() -> None:
    """Forget the cached sign-in (after a new client_secret.json is saved)."""
    global _creds
    with _lock:
        _creds = None


def is_connected() -> bool:
    return config.resolve(config.get("youtube.token_file", "data/youtube_token.json")).exists()


def channel_name() -> str:
    res = service().channels().list(part="snippet", mine=True).execute()
    items = res.get("items", [])
    return items[0]["snippet"]["title"] if items else "(no channel)"


def _clean_tags(tags: list[str]) -> list[str]:
    out, total = [], 0
    for t in tags:
        t = t.replace("<", "").replace(">", "").replace("#", "").strip()
        if t and total + len(t) + 2 <= 480:     # YouTube limit: 500 chars total
            out.append(t)
            total += len(t) + 2
    return out


def upload(file: Path, title: str, description: str, tags: list[str], progress=None) -> str:
    """Upload as PRIVATE. Returns the video id."""
    from googleapiclient.http import MediaFileUpload

    if config.get("youtube.add_shorts_tag", True) and "#shorts" not in (title + description).lower():
        description = description.rstrip() + "\n\n#Shorts"
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:4900],
            "tags": _clean_tags(tags),
            "categoryId": str(config.get("youtube.category_id", "28")),
            "defaultLanguage": config.get("youtube.default_language", "hi"),
            "defaultAudioLanguage": config.get("youtube.default_language", "hi"),
        },
        "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False},
    }
    with _upload_lock:
        media = MediaFileUpload(str(file), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
        req = service().videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            status, response = req.next_chunk(num_retries=5)
            if status and progress:
                progress(status.progress())
        return response["id"]


def update_metadata(video_id: str, title: str, description: str, tags: list[str]) -> None:
    svc = service()
    cur = svc.videos().list(part="snippet", id=video_id).execute()["items"][0]["snippet"]
    cur.update(title=title[:100], description=description[:4900], tags=_clean_tags(tags))
    svc.videos().update(part="snippet", body={"id": video_id, "snippet": cur}).execute()


def set_privacy(video_id: str, privacy: str = "public", publish_at: str | None = None) -> None:
    """privacy: public | unlisted | private. publish_at (ISO 8601 UTC, e.g.
    2026-12-10T12:30:00Z) schedules it: the video stays private until then."""
    status = {"privacyStatus": "private" if publish_at else privacy, "selfDeclaredMadeForKids": False}
    if publish_at:
        status["publishAt"] = publish_at
    service().videos().update(part="status", body={"id": video_id, "status": status}).execute()
