"""One interface to several AI providers: Gemini, ChatGPT (OpenAI), Claude, and local Ollama models.

Every call asks for JSON that matches a schema, so the rest of the app doesn't care which
provider answered. API keys live in the .env file in the app folder (set them from the app's AI settings).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time

from dotenv import dotenv_values

from . import config

ENV_FILE = config.ROOT / ".env"

PROVIDERS = {
    "gemini": {"label": "Google Gemini", "key_env": "GEMINI_API_KEY", "default_model": "gemini-3.8-flash",
               "key_url": "https://aistudio.google.com/apikey"},
    "openai": {"label": "ChatGPT (OpenAI)", "key_env": "OPENAI_API_KEY", "default_model": "",
               "key_url": "https://platform.openai.com/api-keys"},
    "claude": {"label": "Claude (Anthropic)", "key_env": "ANTHROPIC_API_KEY", "default_model": "claude-opus-5-5",
               "key_url": "https://console.anthropic.com/settings/keys"},
    "ollama": {"label": "Ollama (on this PC)", "key_env": None, "default_model": "",
               "key_url": "https://ollama.com/library"},
}


# ---------------------------------------------------------------- settings

def current() -> tuple[str, str]:
    """(provider, model) from config.yaml."""
    p = str(config.get("ai.provider", "gemini")).lower()
    if p not in PROVIDERS:
        p = "gemini"
    return p, str(config.get(f"{p}.model", "") or PROVIDERS[p]["default_model"])


def ollama_host() -> str:
    return str(config.get("ollama.host", "http://localhost:11434")).rstrip("/")


def read_key(provider: str) -> str:
    """Keys come only from .env (never from the process environment, which may hold
    unrelated credentials)."""
    env = PROVIDERS[provider]["key_env"]
    if not env:
        return ""
    v = (dotenv_values(ENV_FILE).get(env) or "").strip() if ENV_FILE.exists() else ""
    return "" if v.startswith("PASTE_") else v


def save_key(provider: str, key: str | None) -> None:
    """Write (or with key=None remove) a provider's key in .env, keeping the other lines."""
    env = PROVIDERS[provider]["key_env"]
    if not env:
        return
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    lines = [l for l in lines if not re.match(rf"\s*#?\s*{env}\s*=", l)]
    if key:
        lines.append(f"{env}={key.strip()}")
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def key_hint(provider: str) -> str:
    k = read_key(provider)
    return f"saved ••••{k[-4:]}" if k else ""


# ---------------------------------------------------------------- one JSON request

class AIError(RuntimeError):
    pass


def ask_json(system: str, user: str, schema: dict, max_tokens: int = 32000,
             provider: str | None = None, model: str | None = None, key: str | None = None) -> dict:
    p, m = current()
    provider = provider or p
    model = model or (m if provider == p else str(config.get(f"{provider}.model", "") or PROVIDERS[provider]["default_model"]))
    if not model:
        raise AIError(f"Choose a {PROVIDERS[provider]['label']} model in AI settings.")
    if provider != "ollama":
        key = key or read_key(provider)
        if not key:
            raise AIError(f"{PROVIDERS[provider]['label']} API key missing — add it in AI settings "
                          f"(get one at {PROVIDERS[provider]['key_url']}).")
    fn = {"gemini": _gemini, "openai": _openai, "claude": _claude, "ollama": _ollama}[provider]
    return fn(system, user, schema, max_tokens, model, key)


def _gemini(system, user, schema, max_tokens, model, key) -> dict:
    from google import genai
    from google.genai import errors, types

    client = genai.Client(api_key=key)
    cfg = types.GenerateContentConfig(system_instruction=system, response_mime_type="application/json",
                                      response_json_schema=schema, max_output_tokens=max_tokens)
    for attempt in range(5):
        try:
            resp = client.models.generate_content(model=model, contents=user, config=cfg)
            break
        except errors.ClientError as e:
            if e.code in (400, 401, 403) and "key" in str(e).lower():
                raise AIError("Gemini API key is invalid — check it in AI settings.") from e
            if e.code == 429 and attempt < 4:            # free-tier rate limit
                time.sleep(20 * (attempt + 1))
                continue
            raise AIError(f"Gemini error {e.code}: {e.message}") from e
        except errors.ServerError as e:
            if attempt < 4:
                time.sleep(10 * (attempt + 1))
                continue
            raise AIError(f"Gemini is unavailable right now ({e.code}).") from e
    if not resp.text:
        reason = resp.candidates[0].finish_reason if resp.candidates else "blocked"
        raise AIError(f"Gemini returned no answer ({reason}).")
    return json.loads(resp.text)


def _openai(system, user, schema, max_tokens, model, key) -> dict:
    import openai

    client = openai.OpenAI(api_key=key, max_retries=4, timeout=600)
    try:
        r = client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format={"type": "json_schema",
                             "json_schema": {"name": "result", "schema": schema, "strict": True}},
            max_completion_tokens=max_tokens,
        )
    except openai.AuthenticationError as e:
        raise AIError("OpenAI API key is invalid — check it in AI settings.") from e
    except openai.RateLimitError as e:
        raise AIError("OpenAI says rate limit / no credits — check billing at platform.openai.com.") from e
    except openai.APIError as e:
        raise AIError(f"OpenAI error: {e}") from e
    msg = r.choices[0].message
    if getattr(msg, "refusal", None):
        raise AIError(f"ChatGPT declined: {msg.refusal}")
    if r.choices[0].finish_reason == "length":
        raise AIError("ChatGPT's answer was cut off (too long).")
    return json.loads(msg.content)


def _claude(system, user, schema, max_tokens, model, key) -> dict:
    import anthropic

    client = anthropic.Anthropic(api_key=key, max_retries=4)
    kwargs = dict(model=model, max_tokens=max_tokens, system=system,
                  messages=[{"role": "user", "content": user}],
                  thinking={"type": "adaptive"},
                  output_config={"effort": config.get("claude.effort", "high"),
                                 "format": {"type": "json_schema", "schema": schema}})
    try:
        # server-side fallback: if the model declines, the API retries on a fallback model
        with client.beta.messages.stream(betas=["server-side-fallback-2026-07-01"],
                                         fallbacks="default", **kwargs) as stream:
            msg = stream.get_final_message()
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
        raise AIError("Claude API key is invalid — check it in AI settings.") from e
    except anthropic.APIConnectionError as e:
        raise AIError("Can't reach Claude — check your internet connection.") from e
    if msg.stop_reason == "refusal":
        raise AIError("Claude declined this request.")
    if msg.stop_reason == "max_tokens":
        raise AIError("Claude's answer was cut off (too long).")
    return json.loads(next(b.text for b in msg.content if b.type == "text"))


def _ollama(system, user, schema, max_tokens, model, key) -> dict:
    import requests

    body = {"model": model, "stream": False, "format": schema,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "options": {"temperature": 0.3, "num_predict": min(max_tokens, 8192)}}
    if not is_cloud_model(model):
        body["options"]["num_ctx"] = int(config.get("ollama.num_ctx", 16384))
    try:
        r = requests.post(f"{ollama_host()}/api/chat", json=body, timeout=900)
    except requests.ConnectionError as e:
        raise AIError("Ollama isn't running — start the Ollama app, then try again.") from e
    if r.status_code != 200:
        err = r.json().get("error", r.text) if r.headers.get("content-type", "").startswith("application/json") else r.text
        if "not found" in str(err).lower():
            raise AIError(f"Ollama model '{model}' isn't downloaded — run:  ollama pull {model}")
        if "unauthorized" in str(err).lower() or r.status_code == 401:
            raise AIError("This is an Ollama cloud model — sign in first:  ollama signin")
        raise AIError(f"Ollama error: {err}")
    content = r.json().get("message", {}).get("content", "")
    try:
        return json.loads(content)
    except json.JSONDecodeError as e:
        raise AIError(f"Ollama model '{model}' didn't return valid JSON — try a bigger model.") from e


# ---------------------------------------------------------------- model lists

def is_cloud_model(name: str) -> bool:
    return name.endswith(":cloud") or name.endswith("-cloud")


def list_models(provider: str, key: str | None = None) -> list[dict]:
    """[{id, note}] — what this account / PC can use."""
    if provider == "ollama":
        import requests
        try:
            tags = requests.get(f"{ollama_host()}/api/tags", timeout=5).json().get("models", [])
        except Exception as e:
            raise AIError("Ollama isn't running — start the Ollama app, then press Refresh.") from e
        vram = hardware().get("vram_gb") or 0
        out = []
        for m in tags:
            name, size = m["name"], m.get("size", 0) / 1e9
            params = (m.get("details") or {}).get("parameter_size", "")
            if is_cloud_model(name):
                note = f"{params} · runs on Ollama cloud (needs ollama signin)"
            elif vram and size <= vram * 0.9:
                note = f"{params} · {size:.1f} GB · fits your GPU ✓"
            else:
                note = f"{params} · {size:.1f} GB · bigger than your GPU, runs slowly on CPU"
            out.append({"id": name, "note": note})
        return out

    key = key or read_key(provider)
    if not key:
        raise AIError(f"Add your {PROVIDERS[provider]['label']} API key first.")
    try:
        if provider == "gemini":
            from google import genai
            skip = ("image", "tts", "embedding", "live", "audio", "omni", "veo", "imagen", "robotics", "computer")
            client = genai.Client(api_key=key)        # keep a reference: the pager needs it open
            names = [m.name.removeprefix("models/") for m in client.models.list()
                     if "generateContent" in (m.supported_actions or [])]
            names = [n for n in names if n.startswith("gemini") and not any(s in n for s in skip)]
            return [{"id": n, "note": ""} for n in sorted(set(names), key=_version_key, reverse=True)]
        if provider == "openai":
            import openai
            skip = ("audio", "realtime", "tts", "image", "transcribe", "search", "embedding", "moderation",
                    "instruct", "dall-e", "whisper", "codex", "sora")
            ids = [m.id for m in openai.OpenAI(api_key=key).models.list()]
            ids = [i for i in ids if (i.startswith("gpt-") or re.match(r"o\d", i)) and not any(s in i for s in skip)]
            return [{"id": i, "note": ""} for i in sorted(set(ids), key=_version_key, reverse=True)]
        if provider == "claude":
            import anthropic
            return [{"id": m.id, "note": m.display_name}
                    for m in anthropic.Anthropic(api_key=key).models.list(limit=50)]
    except AIError:
        raise
    except Exception as e:
        raise AIError(f"Couldn't load {PROVIDERS[provider]['label']} models: {str(e)[:200]}") from e
    return []


def _version_key(name: str):
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", name)[:2]] or [0.0]
    return (nums, -len(name))


# ---------------------------------------------------------------- this PC

_hw_cache: dict = {}


def hardware() -> dict:
    """GPU name / VRAM and system RAM, for choosing a local model."""
    if _hw_cache and time.time() - _hw_cache.get("_t", 0) < 30:
        return {k: v for k, v in _hw_cache.items() if k != "_t"}
    info: dict = {"gpu": None, "vram_gb": None, "vram_free_gb": None, "ram_gb": None}
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip().splitlines()
        if out:
            name, total, used = [x.strip() for x in out[0].split(",")]
            info.update(gpu=name, vram_gb=round(int(total) / 1024, 1),
                        vram_free_gb=round((int(total) - int(used)) / 1024, 1))
    except Exception:
        pass
    try:
        import psutil
        info["ram_gb"] = round(psutil.virtual_memory().total / 1e9)
    except Exception:
        pass
    _hw_cache.clear()
    _hw_cache.update(info, _t=time.time())
    return info


def local_advice() -> str:
    hw = hardware()
    v = hw.get("vram_gb")
    if not v:
        return ("No NVIDIA GPU found — local models will run on the CPU and be slow. "
                "A cloud provider (Gemini / ChatGPT / Claude) is the better choice here.")
    if v < 6:
        size = "3–4B models (about 2–3 GB)"
    elif v < 10:
        size = "7–8B models (about 4–6 GB)"
    elif v < 16:
        size = "up to 14B models (about 9 GB)"
    elif v < 24:
        size = "up to ~20–30B models (about 12–18 GB)"
    else:
        size = "30B+ models"
    return (f"Your GPU has {v:g} GB VRAM ({hw.get('vram_free_gb', '?')} GB free right now; OBS and the "
            f"Whisper step also use it). Best fit: {size}. Smaller local models understand Hinglish less "
            "well than Gemini/ChatGPT/Claude, so expect weaker picks. Download one with e.g.  ollama pull qwen3:8b")
