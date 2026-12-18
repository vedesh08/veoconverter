# VeoConverter

A tiny static website that converts YouTube videos to MP3. One paste box, one
button, one download — no accounts, no format/quality options, no server.

It is built to be opened from your **Veo app** as an external web page:
deep links convert automatically and trigger the download with no tap needed.

Conversion runs on a first-party backend first (`POST /api/convert` — a
Vercel serverless function in production, `server.py` locally), with free
public Cobalt instances as fallback. See "How conversion works" below.

## The two ways it is used

### 1. Normal website — `veoconverter.vercel.app`

Visitors paste a YouTube link, press **Convert to MP3**, and the file downloads.

### 2. Deep link from the app — auto-convert

Open any of these URLs (in a browser, Custom Tab, or your WebView) and the
page converts immediately and downloads the MP3 **without asking anything**:

| Form | Example |
|---|---|
| Video ID | `https://veoconverter.vercel.app/dQw4w9WgXcQ` |
| Full link, raw in path | `https://veoconverter.vercel.app/https://www.youtube.com/watch?v=dQw4w9WgXcQ` |
| Full link, encoded (recommended for full URLs) | `https://veoconverter.vercel.app/?url=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3DdQw4w9WgXcQ` |
| Prefixed | `https://veoconverter.vercel.app/v/dQw4w9WgXcQ` |
| YouTube-style | `https://veoconverter.vercel.app/watch?v=dQw4w9WgXcQ` |

Simplest for the app: if you already have the video ID, open
`https://veoconverter.vercel.app/<VIDEO_ID>`. If you have a full link, use the
`?url=<encoded-link>` form.

Supported pasted links on the homepage: `watch`, `youtu.be`, `shorts`, `live`,
`embed`, `music.youtube.com`, and bare 11-character video IDs.

> **In-app WebViews:** a plain Android `WebView` blocks downloads unless you
> add a download listener that saves the file / hands it to the system
> downloader. Chrome Custom Tabs and the system browser download fine as-is.

## Run locally

Recommended — converts on your own machine, including videos the free
online servers are blocked on:

```powershell
pip install -r requirements.txt   # once: yt-dlp + ffmpeg binary
python server.py                  # http://localhost:3000
```

`server.py` serves the site (with SPA fallback) and adds a yt-dlp backend
at `/api/convert`. The page tries it first, then falls back to the free
online instances.

Static-only alternative (no backend, free online converters only):

```powershell
npx serve -s .          # -s = SPA fallback, needed to test deep links like /<VIDEO_ID>
```

then open <http://localhost:3000>. (Plain `python -m http.server 8000` also
works for the homepage and `?url=…` deep links, but not path-style deep links.)

## Deploy on Vercel + GitHub

1. Push this folder to a GitHub repository.
2. In [vercel.com](https://vercel.com) → **Add New → Project** → import the repo.
3. Framework Preset: **Other**. Build command: *(leave empty)*. Output directory: *(leave empty / root)*.
4. Deploy. `vercel.json` already rewrites every path to `index.html`, which is
   what makes `/<VIDEO_ID>` deep links work.
5. Optional: attach your domain (e.g. `veoconverter.vercel.app`) under
   Project → Settings → Domains.

Every push to the connected branch redeploys automatically.

## How conversion works

1. The browser asks the first-party backend (`POST /api/convert`):
   - **On Vercel:** the serverless function in `api/convert.py` converts
     with the public, no-key [xcasper API](https://ytm.xcasper.tech)
     (`GET https://ytm.xcasper.tech/api/download/<videoId>` → MP3 bytes
     with an attachment filename) first — it works from Vercel's
     datacenter IPs, where YouTube bot-walls yt-dlp. If that fails, the
     free [Samplecut API](https://samplecut.app/developers)
     (`POST https://api.samplecut.app/v1/downloads {"url": …, "response": "file"}`)
     is tried, then yt-dlp (with `yt-dlp-ejs` + Node/Deno). Function
     max duration: 300s.
   - **Locally:** `server.py` converts with yt-dlp on your own machine
     (needs Node.js or Deno installed for the JS runtime).
2. If the backend fails for a video, the browser falls back to free public
   [Cobalt](https://github.com/imputnet/cobalt) instances
   (`POST {"url": …, "downloadMode": "audio", "audioFormat": "mp3"}`),
   which return a short-lived `tunnel` URL serving a real MP3.
   Two instances are configured in `app.js` (`CONFIG.instances`), tried in
   random order over two rounds.
3. Either way the page downloads the file (with progress), verifies it is
   a non-empty MP3, and triggers the save.

### If conversion ever stops working

YouTube blocks downloads from datacenter IPs (Vercel, AWS, etc.) with
"Sign in to confirm you're not a bot", so `yt-dlp` alone cannot convert
reliably from a serverless function. The deployed site therefore relies on
third-party converter APIs: xcasper first, then Samplecut (free tier:
10 calls per 10 minutes per IP). If either changes or goes down, add
another converter to `api/convert.py` or your own Cobalt instance to
`CONFIG.instances` in `app.js`.

### Files

| File | Purpose |
|---|---|
| `index.html` | The whole UI — one input, one button |
| `style.css` | All styling (no framework) |
| `app.js` | Link parsing, deep-link detection, conversion + download |
| `api/convert.py` | Vercel serverless backend: Samplecut first, yt-dlp fallback |
| `server.py` | Optional local server: static site + yt-dlp conversion backend |
| `requirements.txt` | Python deps (yt-dlp, yt-dlp-ejs, ffmpeg binary) |
| `vercel.json` | Rewrite all paths to `index.html` for deep links + function duration/region |
| `404.html` | Same fallback for hosts without rewrites (e.g. GitHub Pages) |
| `favicon.svg` | Play-button icon |

## Limitations to know

- Conversions from the deployed site go through public converter APIs
  (xcasper, then Samplecut); a conversion usually takes 5–25 seconds, and
  Samplecut can take longer for long tracks. Videos over Samplecut's
  60-minute cap only convert through xcasper.
- The page verifies every downloaded file before saving it: if a converter
  returns an empty conversion, it tries the next one instead of saving a
  0-byte file.
- Output quality/bitrate is fixed by the converter (MP3) — by design,
  there are no options.
