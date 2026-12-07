---
name: ai-clipper-setup
description: Install, set up, start and troubleshoot AI Clipper (this folder) on Windows — the local app that turns long screen recordings into YouTube Shorts with Hinglish captions. Use when the user says "set up AI Clipper", "install this", "it doesn't start", "connect YouTube/OBS", "change the AI", or asks how to use this project.
---

# AI Clipper setup helper

AI Clipper is a local web app (Python + FastAPI, `app.py`) that runs at http://localhost:8765.
Speech-to-text (faster-whisper) and rendering (FFmpeg) run on the user's PC; an AI
(Gemini / ChatGPT / Claude / local Ollama) picks moments and writes titles.

## Golden rules
- **Never ask the user to paste an API key, `client_secret.json` contents or passwords into this chat.**
  Keys are entered in the app's **🧠 AI settings** window; the YouTube file is picked in **⚙ Setup → step 2**.
- Don't open, print or copy `.env`, `client_secret.json` or `data/youtube_token.json`.
- Don't upload or publish videos for the user unless they ask; uploads are always private first.
- Explain steps simply — many users are creators, not developers. Reply in the user's language.

## 1. Install
1. Check the folder path has only English letters and no OneDrive sync conflicts; suggest `C:\AI-Clipper` if not.
2. Run the installer (it is idempotent and needs no admin rights):
   `powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1`
   It installs uv → a private Python 3.12 (`tools\python`) → `.venv` packages from `requirements.txt`
   → `requirements-gpu.txt` only if `nvidia-smi` works → FFmpeg into `bin\` if missing → desktop shortcut.
   This takes several minutes; run it in the background if your tools time out, and read `install.log` after.
3. If it fails, read `install.log` and fix the cause (network, antivirus blocking downloads, disk space, path).

## 2. Start
- `Start AI Clipper.bat` (adds `bin\` to PATH, runs `.venv\Scripts\python.exe app.py`, opens the browser).
- Other port: `Start AI Clipper.bat --port 8766`. Check it runs: `GET http://localhost:8765/api/setup/status`.

## 3. Guide the user through ⚙ Setup (in the app)
`GET /api/setup/status` tells you what is missing: `ai.ready`, `youtube.secret`, `youtube.connected`,
`ffmpeg`, `whisper.device` (cuda/cpu), `hardware`.
1. **AI (required).** Easiest: free Gemini key at https://aistudio.google.com/apikey → in the app
   **🧠 AI → Google Gemini → paste → ⚡ Test → Save**. Offline alternative: install Ollama, `ollama pull qwen3:8b`,
   then pick **Ollama** in the same window (the window shows which models fit the GPU).
2. **YouTube (optional).** The user creates their own Google Cloud project (steps are in ⚙ Setup and README):
   enable YouTube Data API v3 → Google Auth Platform (External, add their Gmail as test user) →
   Clients → Desktop app → Download JSON → pick it in ⚙ Setup → Connect YouTube.
   Tell them: new projects keep API uploads private until Google's YouTube API audit; ~6 uploads/day; never share the JSON.
3. **OBS (optional).** OBS → Tools → WebSocket Server Settings → Enable → Apply; recording format Hybrid MP4 or MKV;
   webcam in the same scene. Then **Test OBS connection** in ⚙ Setup.

## Troubleshooting
| Symptom | Check / fix |
|---|---|
| `ffmpeg` not found | `bin\ffmpeg.exe` exists? Re-run the installer. The app must be started via `Start AI Clipper.bat`. |
| Whisper on CPU though there is an NVIDIA GPU | `nvidia-smi` works? Re-run installer (installs `requirements-gpu.txt`). Update the NVIDIA driver. |
| CUDA / cuDNN DLL errors | The app falls back to CPU automatically; reinstall GPU packages with the installer. |
| AI errors | Use ⚡ Test in 🧠 AI settings; the message says what's wrong (invalid key, rate limit, model not downloaded). |
| YouTube "access blocked" | The Gmail isn't a test user, or the OAuth client isn't type *Desktop app*. |
| YouTube sign-in expired | Testing-mode apps expire after 7 days: click Connect YouTube again. |
| OBS not reachable | WebSocket server off, OBS closed, or a password set in `config.yaml` that doesn't match. |
| Port in use | Another copy is running; close it or use `--port`. |

Settings live in `config.yaml` (applied without restart): layout (`face_position`, `face_ratio`, `screen_zoom`),
captions, clip length, `whisper.language`, `obs.min_score`. Projects and rendered Shorts are in `data\jobs\`.
