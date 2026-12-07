# ✂ AI Clipper — long videos → YouTube Shorts, on your own PC

Turn your long tutorial / screen recording into ready-to-post **YouTube Shorts (9:16)** automatically:

* 🎯 **AI picks the best 30–60 second moments** and writes the **title, description and tags**.
* 🖥️ **Screen on top (70%), your face below (30%)** — from a separate phone/camera video *or* the webcam inside your OBS scene. The screen crop follows what's happening (typing, clicks, new windows).
* 💬 **Word-by-word captions** in **Hinglish** (Roman script, e.g. *"Ab hum yahan **click** karenge"*).
* 📤 **One-click upload to YouTube as Private**, then publish or schedule later (optional).
* 🔴 **OBS live mode**: while you stream or record, it checks every few minutes and makes Shorts automatically.
* 🔒 Speech-to-text and video rendering run **on your PC**. Only the transcript text goes to the AI you choose
  (Gemini, ChatGPT, Claude) — or nothing leaves your PC at all with a local **Ollama** model.

📄 **Prefer a printable guide?** Open [`docs/AI-Clipper-Quick-Start.pdf`](docs/AI-Clipper-Quick-Start.pdf) — 5 pages, step by step with screenshots.

---

## What you need

| | |
|---|---|
| **Windows 10 or 11** (64-bit) | |
| **~10 GB free disk space** | app + speech model |
| **NVIDIA graphics card** (recommended) | Without one it still works, just slower. |
| **An AI key** (free) | e.g. a free Google Gemini key — takes 1 minute (see below). |
| OBS Studio *(optional)* | only for live auto-clipping |

## Install (one time, ~5–10 minutes)

1. **Download** this project: green **Code** button → **Download ZIP** (or the ZIP from the Releases page).
2. **Unzip** it to a simple folder, e.g. `C:\AI-Clipper` (avoid folders with non-English letters).
3. Double-click **`Install AI Clipper.bat`**.
   It downloads a private copy of Python, the app's packages, FFmpeg (if you don't have it) and, if you have an NVIDIA card, the GPU libraries. Nothing is installed system-wide and no admin rights are needed.
   If Windows shows *"Windows protected your PC"*, click **More info → Run anyway**.
4. When it says **DONE**, start the app with the **AI Clipper** icon on your desktop (or `Start AI Clipper.bat`).
   Your browser opens at **http://localhost:8765**. Keep the black window open while you use the app.

## First start — the setup guide

The **⚙ Setup** window opens by itself the first time:

1. **AI (required)** — the easiest free option:
   open [aistudio.google.com/apikey](https://aistudio.google.com/apikey) → sign in → **Create API key** → **Copy**.
   In the app: **Open AI settings → Google Gemini →** paste the key → **⚡ Test → Save**.
2. **YouTube upload (optional)** — follow the steps shown in the window (details below).
3. **OBS live (optional)** — turn on OBS's WebSocket server and press **Test OBS connection**.

## Make Shorts

1. **Screen recording** → **Browse** → pick your video (OBS recording or any screen video).
2. **Face video** *(optional)* → **Add** → pick your phone/camera video(s). It's lined up with the screen recording **automatically by matching your voice** — the two don't need to start at the same moment. Several files are fine.
3. *(Optional)* write one line about the topic → **✂ Make Shorts**.
4. Review each Short: watch it, edit the title/description/tags, nudge the start/end, fix caption words → **Save** (it re-renders).
5. **⬇ MP4** to download, or **⬆ Upload as private** → later **Make public now** or **Schedule**.

A 45-minute video takes about 5–10 minutes with an NVIDIA GPU. The very first video also downloads the speech model once (~1.5–3 GB).

## Choosing the AI (🧠 AI button)

| Option | What you need | Notes |
|---|---|---|
| **Google Gemini** *(recommended)* | free key from [aistudio.google.com/apikey](https://aistudio.google.com/apikey) | Free tier is enough. Very good with Hindi/Hinglish. |
| **ChatGPT (OpenAI)** | key from [platform.openai.com/api-keys](https://platform.openai.com/api-keys) + credits | |
| **Claude (Anthropic)** | key from [console.anthropic.com](https://console.anthropic.com/settings/keys) + credits | |
| **Ollama (on your PC)** | the free [Ollama](https://ollama.com) app + a model, e.g. `ollama pull qwen3:8b` | 100% offline and free. The window shows your GPU and which models fit. Small models pick weaker moments. |

Keys are saved only on your PC (in the `.env` file in the app folder) and are never shown again in the page.
On Gemini's free tier, Google may use the text you send to improve its products.

## YouTube upload setup (optional, ~10 minutes, free)

You need your **own** Google Cloud project — this is how Google lets an app upload to *your* channel.

1. Open [console.cloud.google.com](https://console.cloud.google.com/projectcreate) with the Google account that owns your channel → create a project named `AI Clipper`.
2. Open [YouTube Data API v3](https://console.cloud.google.com/apis/library/youtube.googleapis.com) → **Enable**.
3. Open [Google Auth Platform](https://console.cloud.google.com/auth/overview) → **Get started**: app name `AI Clipper`, your email, audience **External**, agree → **Create**.
4. **Audience → Test users → Add users** → your Gmail → **Save**.
5. **Clients → Create client** → type **Desktop app** → **Create** → **Download JSON**.
6. In AI Clipper: **⚙ Setup → step 2 → Choose File** → pick that JSON → **Connect YouTube** → sign in and allow access.
   On *"Google hasn't verified this app"* click **Advanced → Go to AI Clipper (unsafe)** — it's your own app.

> **Good to know**
> * Uploads are always **Private** first.
> * Google keeps videos uploaded through a **new, unaudited** API project **private** until you pass its free
>   [YouTube API audit](https://support.google.com/youtube/contact/yt_api_form) ("a personal tool that uploads Shorts to my own channel"). Until then, you can still download the MP4 and upload it yourself.
> * The free quota allows about **6 uploads per day**.
> * While your Google app is in *Testing* mode, the YouTube sign-in expires every 7 days — just click **Connect YouTube** again
>   (or press **Publish app** on the Google Auth Platform → Audience page).
> * Never share your `client_secret.json` — it belongs to your Google project.

## OBS live auto-clipping (optional)

1. OBS → **Tools → WebSocket Server Settings** → tick **Enable WebSocket server** → **Apply**. The app reads the password itself.
2. OBS → **Settings → Output → Recording format**: **Hybrid MP4** or **MKV** (plain MP4 can't be read while recording).
3. Put your webcam in the same OBS scene — the app finds it and puts your face below the screen. If the webcam is hidden, live Shorts are screen-only with the title on top.
4. In the app, press **Start live auto-clip**. When you go live it starts recording if needed; every 4 minutes it checks the last 6 minutes, and moments the AI scores **7/10 or higher** become Shorts. The live log shows the best score each time.
5. When you stop recording in OBS, it checks the last minutes one more time. For the best result, also run the full recording as a normal project afterwards.

## Settings (`config.yaml`, changes apply without restart)

| Setting | What it does |
|---|---|
| `layout.face_position` | `bottom` = screen on top, face below (default); `top` = face on top |
| `layout.face_ratio` | face share of the height (`0.30` = 30%) |
| `layout.screen_mode` | `smart` (follows activity), `center`, `fit` (whole screen, smaller) |
| `layout.screen_zoom` | `1.2` zooms into the screen; `0.72` shows a wider area |
| `captions.*` | font, size, colours, words per line, position |
| `clips.*` | min/max length, how many Shorts per 10 minutes |
| `whisper.language` | spoken language (`hi` = Hindi/Hinglish, `en` = English, …) |
| `whisper.model` | `auto`, `large-v3` (best Hindi), `large-v3-turbo` (faster) |
| `obs.min_score` | live mode: minimum AI score for a Short (default 7) |

## Troubleshooting

| Problem | Fix |
|---|---|
| Installer failed | Check the internet connection and run `Install AI Clipper.bat` again. Share `install.log` when asking for help. |
| "AI key missing / invalid" | **🧠 AI** → paste the key again → **⚡ Test**. |
| Gemini says rate limit (429) | Free-tier limit — the app waits and retries automatically. |
| Speech-to-text is very slow | No NVIDIA GPU was found, so it runs on the CPU. It still works; long videos take longer. |
| "Can't reach OBS" | Open OBS and enable the WebSocket server (step 1 above). |
| YouTube "access blocked" | Add your Gmail as a **Test user** (YouTube setup step 4). |
| Port 8765 already in use | Another copy is running — close its black window, or start with `Start AI Clipper.bat --port 8766`. |

## Update to a new version

Download the new ZIP, unzip it over the old folder (your `.env`, `client_secret.json` and `data` folder are kept), and run `Install AI Clipper.bat` again.

## Use it with Claude Code (optional)

If you use [Claude Code](https://claude.com/claude-code), open this folder in it and say **"set up AI Clipper"** —
the included skill installs it, checks everything and walks you through the setup.

## Privacy

Your videos never leave your PC. Speech-to-text (Whisper) and rendering (FFmpeg) run locally.
Only the transcript text is sent to the AI you choose (or nothing, with Ollama). YouTube uploads go directly from your PC to your channel.

## License

MIT — free to use, change and share. See [LICENSE](LICENSE).
