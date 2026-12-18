"""VeoConverter local server.

Serves the static site (with SPA fallback, like vercel.json) and adds
POST /api/convert, which converts a video with yt-dlp *on this machine*.
Running the conversion locally bypasses the bot/login blocks that free
datacenter converter instances hit on some videos.

Usage:
    pip install -r requirements.txt
    python server.py            # http://localhost:3000

If yt-dlp is not installed the site still serves normally and the page
falls back to the free online converter instances.
"""

import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("PORT", "3000"))
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

try:
    import yt_dlp  # noqa: F401
    HAVE_YTDLP = True
except Exception:
    HAVE_YTDLP = False


def ffmpeg_location():
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def js_runtimes():
    # Current yt-dlp needs a JS runtime + the yt-dlp-ejs solver package
    # to solve YouTube's n-parameter challenge, otherwise downloads 403.
    runtimes = {}
    if shutil.which("node"):
        runtimes["node"] = {}
    if shutil.which("deno"):
        runtimes["deno"] = {}
    return runtimes


def convert_to_mp3(video_id, fmt="140/bestaudio/best"):
    """Convert with yt-dlp. Returns (mp3_bytes, title). Raises on failure."""
    from yt_dlp import YoutubeDL

    with tempfile.TemporaryDirectory(prefix="veo-") as tmp:
        opts = {
            "format": fmt,
            "js_runtimes": js_runtimes(),
            "postprocessors": [
                {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "128"}
            ],
            "outtmpl": os.path.join(tmp, "audio.%(ext)s"),
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "socket_timeout": 30,
        }
        ff = ffmpeg_location()
        if ff:
            opts["ffmpeg_location"] = ff
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(
                f"https://www.youtube.com/watch?v={video_id}", download=True
            )
            downloads = info.get("requested_downloads") or []
            path = downloads[0]["filepath"] if downloads else info.get("filepath")
            if not path or not os.path.isfile(path):
                raise RuntimeError("yt-dlp produced no file")
            with open(path, "rb") as fh:
                return fh.read(), info.get("title") or video_id


def safe_filename(title, video_id):
    base = re.sub(r'[\\/:*?"<>|]', "", title or "").strip()
    base = base.encode("ascii", "ignore").decode("ascii").strip()
    return (base[:120] + ".mp3") if base else f"VeoConverter-{video_id}.mp3"


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    # --- API -------------------------------------------------------------
    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/convert":
            self.handle_convert()
        else:
            self.send_error(404)

    def handle_convert(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception:
            return self.send_json(400, {"error": "bad request"})
        video_id = str(payload.get("videoId") or "")
        if not VIDEO_ID_RE.match(video_id):
            return self.send_json(400, {"error": "invalid video id"})
        if not HAVE_YTDLP:
            return self.send_json(503, {"error": "yt-dlp not installed (pip install -r requirements.txt)"})
        # YouTube occasionally 403s a download (throttling); one retry
        # with a short pause clears most of those transient failures.
        mp3_bytes, title = None, video_id
        for attempt in range(2):
            try:
                mp3_bytes, title = convert_to_mp3(video_id)
                break
            except Exception as exc:  # yt-dlp errors, network, ffmpeg missing…
                print(f"[convert] {video_id} attempt {attempt + 1} failed: {exc}", file=sys.stderr, flush=True)
                if attempt == 0:
                    time.sleep(2)
        if mp3_bytes is None:
            return self.send_json(502, {"error": "conversion failed"})
        if len(mp3_bytes) < 1000:
            return self.send_json(502, {"error": "empty conversion"})
        filename = safe_filename(title, video_id)
        print(f"[convert] {video_id} -> {len(mp3_bytes)} bytes ({filename})", flush=True)
        self.send_response(200)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(mp3_bytes)))
        self.end_headers()
        self.wfile.write(mp3_bytes)

    def send_json(self, status, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # --- static site -------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if not os.path.isfile(os.path.join(ROOT, parsed.path.lstrip("/"))):
            self.path = "/index.html" + (("?" + parsed.query) if parsed.query else "")
        super().do_GET()

    def log_message(self, fmt, *args):
        sys.stderr.write("  " + (fmt % args) + "\n")


if __name__ == "__main__":
    if not HAVE_YTDLP:
        print("WARNING: yt-dlp not installed — site will use online converters only.")
        print("         Install with: pip install -r requirements.txt")
    with ThreadingHTTPServer(("127.0.0.1", PORT), Handler) as srv:
        print(f"VeoConverter running at http://localhost:{PORT}/  (local yt-dlp backend: {'on' if HAVE_YTDLP else 'off'})", flush=True)
        srv.serve_forever()
