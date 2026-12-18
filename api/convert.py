"""Vercel serverless backend: POST /api/convert {"videoId": "..."} -> MP3 bytes.

Conversion order (each keeps its own timeout inside a shared 280s budget):
1. xcasper (https://ytm.xcasper.tech/api/download/<id>) — public, no-key
   API that returns the MP3 directly with an attachment filename. Fast
   (seconds) and works from Vercel's datacenter IPs, where yt-dlp is
   bot-walled by YouTube. Retried once if the stream comes back empty
   (seen occasionally on a fresh cold start).
2. Samplecut API (https://api.samplecut.app) — public, no-key API that
   returns the converted MP3 file. Free tier: 10 calls / 10 min per IP;
   also works from Vercel's IPs.
3. yt-dlp on this machine — the same engine as server.py (kept as a
   last resort; usually fails from datacenter IPs).

The browser additionally falls back to Cobalt instances in app.js if this
endpoint fails for a video.
"""

import json
import os
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
MIN_MP3_BYTES = 1000
TOTAL_BUDGET_SEC = 280

XCASPER_URL = "https://ytm.xcasper.tech/api/download/"
XCASPER_TIMEOUT = 70
XCASPER_ATTEMPTS = 2

SAMPLECUT_URL = "https://api.samplecut.app/v1/downloads"
SAMPLECUT_TIMEOUT = 110
SAMPLECUT_MIN_REMAINING = 20

# yt-dlp attempts: (player_clients, format). Current yt-dlp needs a JS
# runtime (node/deno) + the yt-dlp-ejs solver package to solve YouTube's
# n-parameter challenge, otherwise downloads 403. Format 140 (m4a) is
# tried first: it is near-universal and transcodes cleanly to MP3.
YTDLP_ATTEMPTS = [
    (None, "140/bestaudio/best"),
    (None, "bestaudio/best"),
    (["web"], "140/bestaudio/best"),
]

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def looks_like_mp3(data, content_type):
    """Reject empty files and HTML error pages that claim to be audio."""
    if len(data) < MIN_MP3_BYTES:
        return False
    head = data[:256].lstrip().lower()
    if head.startswith(b"<") or b"<html" in head:
        return False
    ctype = (content_type or "").lower()
    return "audio" in ctype or data[:3] == b"ID3" or data[:1] == b"\xff"


def filename_title(disposition):
    """Extract the (UTF-8) filename from a Content-Disposition header."""
    if not disposition:
        return ""
    m = re.search(r"filename\*\s*=\s*UTF-8''([^;]+)", disposition, re.I)
    if m:
        return urllib.parse.unquote(m.group(1).strip().strip('"'))
    m = re.search(r'filename\s*=\s*"([^"]+)"', disposition, re.I)
    if m:
        return m.group(1).strip()
    m = re.search(r"filename\s*=\s*([^;]+)", disposition, re.I)
    return m.group(1).strip().strip('"') if m else ""


def convert_via_xcasper(video_id, timeout):
    """Fetch the MP3 from xcasper. Returns (mp3_bytes, title)."""
    last = "no attempt"
    for attempt in range(XCASPER_ATTEMPTS):
        remaining = timeout - attempt * 25
        if remaining < 8:
            break
        req = urllib.request.Request(
            XCASPER_URL + video_id,
            headers={"User-Agent": UA, "Accept": "audio/mpeg,*/*"},
        )
        try:
            with urllib.request.urlopen(req, timeout=remaining) as res:
                ctype = res.headers.get("Content-Type") or ""
                disp = res.headers.get("Content-Disposition") or ""
                data = res.read()
                title = filename_title(disp)
            if looks_like_mp3(data, ctype):
                if title.lower().endswith(".mp3"):
                    title = title[:-4]
                return data, title or video_id
            last = f"invalid response (type={ctype!r}, {len(data)} bytes)"
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:160].decode("utf-8", "ignore")
            last = f"HTTP {exc.code}: {detail}"
        except Exception as exc:  # timeout, reset, incomplete stream…
            last = str(exc)[:160]
    raise RuntimeError(last)


def convert_via_samplecut(video_id, timeout):
    """Convert through the Samplecut API. Returns (mp3_bytes, title)."""
    body = json.dumps(
        {
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "response": "file",
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        SAMPLECUT_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "VeoConverter/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            ctype = res.headers.get("Content-Type") or ""
            data = res.read()
            title = urllib.parse.unquote(res.headers.get("X-Samplecut-Title") or "")
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:200].decode("utf-8", "ignore")
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from None
    if not looks_like_mp3(data, ctype):
        raise RuntimeError(
            f"returned no audio (type={ctype!r}, {len(data)} bytes)"
        )
    return data, title


def js_runtimes():
    runtimes = {}
    if shutil.which("node"):
        runtimes["node"] = {}
    if shutil.which("deno"):
        runtimes["deno"] = {}
    return runtimes


def ffmpeg_location():
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _try_ytdlp(video_id, player_clients, fmt):
    """One yt-dlp conversion attempt. Returns (mp3_bytes, title). Raises on failure."""
    from yt_dlp import YoutubeDL

    with tempfile.TemporaryDirectory(prefix="veo-") as tmp:
        opts = {
            "format": fmt,
            "js_runtimes": js_runtimes(),
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "128",
                }
            ],
            "outtmpl": os.path.join(tmp, "audio.%(ext)s"),
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "socket_timeout": 15,
            "retries": 2,
            "fragment_retries": 2,
        }
        ff = ffmpeg_location()
        if ff:
            opts["ffmpeg_location"] = ff
        if player_clients:
            opts["extractor_args"] = {"youtube": {"player_client": player_clients}}
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(
                f"https://www.youtube.com/watch?v={video_id}", download=True
            )
            downloads = info.get("requested_downloads") or []
            path = downloads[0]["filepath"] if downloads else info.get("filepath")
            if not path or not os.path.isfile(path):
                raise RuntimeError("yt-dlp produced no file")
            with open(path, "rb") as fh:
                data = fh.read()
            if len(data) < MIN_MP3_BYTES:
                raise RuntimeError("empty conversion")
            return data, info.get("title") or video_id


def convert_via_ytdlp(video_id, timeout):
    """Convert with yt-dlp, trying fallback player clients. Raises on failure."""
    last_exc = None
    started = time.monotonic()
    for clients, fmt in YTDLP_ATTEMPTS:
        if time.monotonic() - started > timeout - 10:
            break
        try:
            return _try_ytdlp(video_id, clients, fmt)
        except Exception as exc:  # bot-check, missing formats, network…
            last_exc = exc
    raise RuntimeError(f"yt-dlp failed: {last_exc}")


def safe_filename(title, video_id):
    base = title or ""
    if base.lower().endswith(".mp3"):
        base = base[:-4]
    base = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", base)
    base = re.sub(r"\s+", " ", base).strip()
    base = base.encode("ascii", "ignore").decode("ascii").strip(" .")
    return (base[:120].rstrip(" .") + ".mp3") if base else f"VeoConverter-{video_id}.mp3"


class handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # keep function logs quiet
        pass

    def send_json(self, status, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:
            return self.send_json(400, {"error": "bad request"})
        video_id = str(payload.get("videoId") or "")
        if not VIDEO_ID_RE.match(video_id):
            return self.send_json(400, {"error": "invalid video id"})

        deadline = time.monotonic() + TOTAL_BUDGET_SEC
        errors = []
        converters = (
            ("xcasper", convert_via_xcasper),
            ("samplecut", convert_via_samplecut),
            ("yt-dlp", convert_via_ytdlp),
        )
        for name, convert in converters:
            remaining = deadline - time.monotonic()
            if name == "samplecut" and remaining < SAMPLECUT_MIN_REMAINING:
                errors.append(f"{name}: skipped (time budget)")
                continue
            if name == "yt-dlp" and remaining < 25:
                errors.append(f"{name}: skipped (time budget)")
                continue
            timeout = {
                "xcasper": XCASPER_TIMEOUT,
                "samplecut": min(SAMPLECUT_TIMEOUT, max(20, remaining - 15)),
                "yt-dlp": max(20, remaining - 10),
            }[name]
            try:
                mp3_bytes, title = convert(video_id, timeout)
            except Exception as exc:  # try the next converter
                errors.append(f"{name}: {exc}"[:220])
                continue
            filename = safe_filename(title, video_id)
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{filename}"; filename*=UTF-8\'\'{urllib.parse.quote(filename)}',
            )
            self.send_header("Content-Length", str(len(mp3_bytes)))
            self.end_headers()
            self.wfile.write(mp3_bytes)
            return
        return self.send_json(
            502, {"error": "conversion failed: " + " | ".join(errors)[:500]}
        )

    def do_GET(self):
        self.send_json(405, {"error": "POST a videoId to convert"})
