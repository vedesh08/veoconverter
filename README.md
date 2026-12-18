# VeoConverter

A tiny static website that converts YouTube videos to MP3. One paste box, one
button, one download — no accounts, no format/quality options, no server.

It is built to be opened from your **Veo app** as an external web page:
deep links convert automatically and trigger the download with no tap needed.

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

There is no backend. The browser:

1. Sends the canonical video URL to a free public
   [Cobalt](https://github.com/imputnet/cobalt) instance
   (`POST {"url": …, "downloadMode": "audio", "audioFormat": "mp3"}`).
2. Cobalt returns a short-lived `tunnel` URL serving a real MP3.
3. The page downloads that file (with progress) and triggers the save.

Two instances are configured in `app.js` (`CONFIG.instances`) and tried in
random order; if one is down or rate-limited, the next is used.

### If conversion ever stops working

Public instances come and go. To fix it, edit `CONFIG.instances` in `app.js`
and add API hosts from [cobalt.directory](https://cobalt.directory) that don't
require a key, or self-host Cobalt (see the Cobalt repo's run-an-instance
docs) and put your instance's URL there.

Alternatively, get a free key for the official API at
[cobalt.tools](https://cobalt.tools) and paste it into `CONFIG.apiKey` in
`app.js` — it is then tried first.

### Files

| File | Purpose |
|---|---|
| `index.html` | The whole UI — one input, one button |
| `style.css` | All styling (no framework) |
| `app.js` | Link parsing, deep-link detection, conversion + download |
| `server.py` | Optional local server: static site + yt-dlp conversion backend |
| `requirements.txt` | Python deps for `server.py` (yt-dlp, ffmpeg binary) |
| `vercel.json` | Rewrite all paths to `index.html` for deep links |
| `404.html` | Same fallback for hosts without rewrites (e.g. GitHub Pages) |
| `favicon.svg` | Play-button icon |

## Limitations to know

- Depends on free public Cobalt instances, so a video can occasionally fail
  when all of them are busy/blocked — the page then asks the user to retry.
- The page verifies every downloaded file before saving it: if an instance
  returns an empty conversion (which happens for videos YouTube login-walls
  for datacenter IPs), it tries the next converter instead of saving a
  0-byte file. Locally, `server.py` converts from your own machine and
  handles those videos; on the static Vercel deployment they show the error
  message instead (converting them there would need the same yt-dlp backend
  deployed as a serverless function).
- Output quality/bitrate is fixed by the service (128 kbps MP3) — by design,
  there are no options.
