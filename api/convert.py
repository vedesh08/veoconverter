"""Vercel serverless backend: POST /api/convert {"videoId": "..."} -> MP3 bytes.

Same yt-dlp conversion as the local server.py, deployed as a Vercel
Python function so the static site has a first-party converter instead
of depending only on free public Cobalt instances (which increasingly
get YouTube-login-blocked). The browser falls back to Cobalt instances
if this function fails for a given video.

Deployed via Vercel's Python runtime (class name must be `handler`).
Deps come from the root requirements.txt (yt-dlp + imageio-ffmpeg).
"""

import json
import os
import re
import shutil
import tempfile
from http.server import BaseHTTPRequestHandler

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
MIN_MP3_BYTES = 1000

# Attempts: (player_clients, format). Current yt-dlp needs a JS runtime
# (node/deno) + the yt-dlp-ejs solver package to solve YouTube's
# n-parameter challenge, otherwise downloads 403. Format 140 (m4a) is
# tried first: it is near-universal and transcodes cleanly to MP3.
CLIENT_ATTEMPTS = [
    (None, "140/bestaudio/best"),
    (None, "bestaudio/best"),
    (["web"], "140/bestaudio/best"),
]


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


def _try_convert(video_id, player_clients, fmt):
    """One conversion attempt. Returns (mp3_bytes, title). Raises on failure."""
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
            "socket_timeout": 20,
            "retries": 3,
            "fragment_retries": 3,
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


def convert_to_mp3(video_id):
    """Convert with yt-dlp, trying fallback player clients. Raises on failure."""
    last_exc = None
    for clients, fmt in CLIENT_ATTEMPTS:
        try:
            return _try_convert(video_id, clients, fmt)
        except Exception as exc:  # bot-check, missing formats, network…
            last_exc = exc
    raise RuntimeError(f"all conversion attempts failed: {last_exc}")


def safe_filename(title, video_id):
    base = re.sub(r'[\\/:*?"<>|]', "", title or "").strip()
    base = base.encode("ascii", "ignore").decode("ascii").strip()
    return (base[:120] + ".mp3") if base else f"VeoConverter-{video_id}.mp3"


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
        try:
            mp3_bytes, title = convert_to_mp3(video_id)
        except Exception as exc:
            return self.send_json(
                502,
                {
                    "error": f"conversion failed: {exc}"[:300],
                    "jsRuntimes": sorted(js_runtimes().keys()),
                },
            )
        filename = safe_filename(title, video_id)
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header(
            "Content-Disposition", f'attachment; filename="{filename}"'
        )
        self.send_header("Content-Length", str(len(mp3_bytes)))
        self.end_headers()
        self.wfile.write(mp3_bytes)

    def do_GET(self):
        self.send_json(405, {"error": "POST a videoId to convert"})
