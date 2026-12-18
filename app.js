"use strict";

/* ------------------------------------------------------------------
   VeoConverter — static YouTube → MP3 converter.

   Conversion order:
   1. First-party backend (api/convert.py on Vercel, or server.py +
      yt-dlp locally) — handles videos free servers are blocked on.
   2. Free public Cobalt instances — fallback whenever the backend
      fails for a video.
   Either way the downloaded file is verified non-empty before saving.
------------------------------------------------------------------ */

const CONFIG = {
  // First-party backend endpoint: the Vercel serverless function
  // (api/convert.py) in production, or server.py when running locally.
  // Set to "" to disable. Cobalt instances below are the fallback.
  localBackend: "/api/convert",
  // Free public Cobalt instances that allow API use without a key.
  // If one goes down the next is tried automatically.
  // Find more at https://cobalt.directory — just add their API host here.
  instances: [
    "https://cobaltapi.cjs.nz",
    "https://rue-cobalt.xenon.zone",
  ],
  // Optional: paste an api.cobalt.tools key here to use the official
  // API (tried first). Leave empty to use the free instances above.
  apiKey: "",
  // backend: the Vercel function allows up to 300s (long tracks take a
  // while when the first converters fail over); 295s leaves margin
  // before the browser aborts and falls back to Cobalt instances.
  timeouts: { api: 45000, download: 180000, backend: 295000 },
};

// Genuine MP3s are far larger than this; anything under it means the
// converter failed upstream and returned an empty/truncated file.
const MIN_MP3_BYTES = 1000;

const VIDEO_ID_RE = /^[A-Za-z0-9_-]{11}$/;

function canonicalUrl(videoId) {
  return "https://www.youtube.com/watch?v=" + videoId;
}

/* Extract an 11-char video ID from almost any YouTube-shaped input:
   watch / shorts / live / embed / music / youtu.be links, or a bare ID. */
function extractVideoId(input) {
  if (!input) return null;
  let text = String(input).trim();
  if (!text) return null;
  if (VIDEO_ID_RE.test(text)) return text;

  // Links pasted without a scheme, e.g. "youtube.com/watch?v=…"
  if (!/^[a-z][a-z0-9+.-]*:/i.test(text) && (/^[\w-]+(\.[\w-]+)+/.test(text) || text.startsWith("/"))) {
    text = "https://" + text.replace(/^\/+/, "");
  }

  try {
    const url = new URL(text);
    const host = url.hostname.replace(/^www\.|^m\./, "");
    const parts = url.pathname.split("/").filter(Boolean);

    if (host === "youtu.be" && parts[0] && VIDEO_ID_RE.test(parts[0])) return parts[0];
    if (host.endsWith("youtube.com") || host.endsWith("youtube-nocookie.com")) {
      const v = url.searchParams.get("v");
      if (v && VIDEO_ID_RE.test(v)) return v;
      const kind = parts[0];
      if ((kind === "shorts" || kind === "live" || kind === "embed" || kind === "v") &&
          parts[1] && VIDEO_ID_RE.test(parts[1])) return parts[1];
    }
    // Any other host: still accept a bare ID in the usual spots.
    const v = url.searchParams.get("v");
    if (v && VIDEO_ID_RE.test(v)) return v;
    for (const part of parts) if (VIDEO_ID_RE.test(part)) return part;
  } catch (_) {
    // Not a parseable URL — fall through to the loose patterns below.
  }

  const patterns = [/[?&]v=([A-Za-z0-9_-]{11})/, /youtu\.be\/([A-Za-z0-9_-]{11})/, /\/(?:shorts|live|embed|v)\/([A-Za-z0-9_-]{11})/];
  for (const re of patterns) {
    const m = text.match(re);
    if (m) return m[1];
  }
  return null;
}

function safeDecode(s) {
  try { return decodeURIComponent(s); } catch (_) { return s; }
}

/* Find a video ID in a deep link / URL the app opened us with.
   Supported shapes (all auto-convert, no click needed):
     /<VIDEO_ID>
     /<full YouTube URL, raw or percent-encoded>
     /v/<VIDEO_ID-or-URL>   /d/…   /convert/…
     /watch?v=<VIDEO_ID>
     /?url=<encoded YouTube URL>   /?v=<VIDEO_ID>   /?link=…  /?video=…
   Returns null on the plain homepage. */
function videoIdFromDeepLink(loc) {
  const search = (loc && loc.search) || "";
  const params = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  for (const key of ["url", "link", "u", "v", "video", "id"]) {
    const val = params.get(key);
    if (val) {
      const id = extractVideoId(safeDecode(val));
      if (id) return id;
    }
  }

  const rawPath = ((loc && loc.pathname) || "").replace(/^\/+/, "");
  if (rawPath) {
    const candidates = [];
    const decoded = safeDecode(rawPath);
    candidates.push(rawPath, decoded);
    // Raw full URL in the path loses its query to location.search:
    // /https://youtube.com/watch  +  ?v=ID  →  rebuild it.
    candidates.push(decoded + search, rawPath + search);
    // Percent-encoded whole URL in one path segment:
    candidates.push(safeDecode(rawPath + search));
    // Prefixes like /v/…, /d/…, /convert/….
    for (const c of candidates.slice()) {
      const stripped = c.replace(/^(?:v|d|convert|watch)\//i, "");
      if (stripped !== c) candidates.push(stripped);
    }
    // Joins starting mid-path, e.g. "https:/youtube.com/watch?v=…" remnants.
    for (const c of candidates.slice()) {
      const segs = c.split("/");
      for (let i = 1; i < segs.length; i++) candidates.push(segs.slice(i).join("/"));
    }
    for (const c of candidates) {
      const id = extractVideoId(c);
      if (id) return id;
    }
  }

  const hash = ((loc && loc.hash) || "").replace(/^#/, "");
  if (hash) {
    if (hash.includes("=")) {
      const hp = new URLSearchParams(hash);
      for (const key of ["url", "link", "u", "v", "video", "id"]) {
        if (hp.get(key)) {
          const id = extractVideoId(safeDecode(hp.get(key)));
          if (id) return id;
        }
      }
    }
    const id = extractVideoId(safeDecode(hash));
    if (id) return id;
  }
  return null;
}

function sanitizeFilename(name, videoId) {
  let base = String(name || "")
    .replace(/[\\/:*?"<>|]/g, "")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/^\.+/, "")
    .replace(/\.mp3$/i, "");
  if (!base) base = videoId ? "VeoConverter-" + videoId : "VeoConverter-audio";
  if (base.length > 120) base = base.slice(0, 120).trim();
  return base + ".mp3";
}

/* Pull a filename out of a Content-Disposition header, if present. */
function filenameFromDisposition(header) {
  if (!header) return "";
  const star = header.match(/filename\*=UTF-8''([^;]+)/i);
  if (star) {
    try { return decodeURIComponent(star[1].trim()); } catch (_) { return star[1].trim(); }
  }
  const plain = header.match(/filename="([^"]+)"/i) || header.match(/filename=([^;]+)/i);
  return plain ? plain[1].trim() : "";
}

/* ------------------------- conversion ------------------------- */

function instanceList() {
  const list = CONFIG.instances.map((base) => ({ base: base.replace(/\/+$/, "") }));
  if (CONFIG.apiKey) list.unshift({ base: "https://api.cobalt.tools", apiKey: CONFIG.apiKey });
  // Shuffle so one busy/dead instance isn't always hit first.
  for (let i = list.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [list[i], list[j]] = [list[j], list[i]];
  }
  return list;
}

async function fetchWithTimeout(url, options, ms) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), ms);
  try {
    return await fetch(url, Object.assign({}, options, { signal: controller.signal }));
  } finally {
    clearTimeout(timer);
  }
}

/* Read a fetch Response fully into a Blob, verifying it is a real file.
   Throws if empty/truncated — some converter instances answer with a
   "tunnel" link that streams 0 bytes when YouTube blocks the video
   (login wall), and that must never be saved as a 0 B file. */
async function readVerifiedBlob(res, onProgress) {
  if (!res.ok) throw new Error("download failed: " + res.status);
  const total = Number(res.headers.get("content-length")) || 0;
  let blob;
  if (!res.body || !total) {
    blob = await res.blob();
    if (onProgress) onProgress(1);
  } else {
    const reader = res.body.getReader();
    const chunks = [];
    let loaded = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      chunks.push(value);
      loaded += value.byteLength;
      if (onProgress) onProgress(loaded / total);
    }
    blob = new Blob(chunks, { type: "audio/mpeg" });
  }
  if (!blob || blob.size < MIN_MP3_BYTES) {
    throw new Error("converter returned an empty file");
  }
  return blob;
}

async function downloadBlob(url, onProgress) {
  const res = await fetch(url);
  return readVerifiedBlob(res, onProgress);
}

/* Ask one Cobalt instance to convert; resolves with { tunnelUrl, filename }. */
async function requestConvertUrl(instance, videoUrl) {
  const headers = { "Accept": "application/json", "Content-Type": "application/json" };
  if (instance.apiKey) headers["Authorization"] = "Api-Key " + instance.apiKey;
  const res = await fetchWithTimeout(instance.base + "/", {
    method: "POST",
    headers,
    body: JSON.stringify({ url: videoUrl, downloadMode: "audio", audioFormat: "mp3", audioBitrate: "128" }),
  }, CONFIG.timeouts.api);
  const data = await res.json().catch(() => null);
  if (!res.ok || !data || !data.url || (data.status !== "tunnel" && data.status !== "redirect")) {
    throw new Error("instance did not return a file: " + (data && data.status ? data.status : res.status));
  }
  return { tunnelUrl: data.url, filename: data.filename || "" };
}

/* Local backend (server.py): converts on this machine with yt-dlp and
   returns the MP3 bytes directly. Throws quickly when no backend is
   running (e.g. the deployed static site), so callers fall through. */
async function convertViaLocalBackend(videoId, onProgress) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), CONFIG.timeouts.backend);
  try {
    const res = await fetch(CONFIG.localBackend, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ videoId }),
      signal: controller.signal,
    });
    const type = res.headers.get("content-type") || "";
    if (!res.ok || !type.includes("audio")) {
      let detail = "";
      try {
        const err = await res.json();
        if (err && err.error) detail = ": " + String(err.error).slice(0, 200);
      } catch (_) {}
      throw new Error("backend failed (status " + res.status + ")" + detail);
    }
    const filename = filenameFromDisposition(res.headers.get("content-disposition"));
    const blob = await readVerifiedBlob(res, onProgress);
    return { blob, filename };
  } finally {
    clearTimeout(timer);
  }
}

/* --------------------------- browser UI --------------------------- */

if (typeof document !== "undefined") {
  const form = document.getElementById("convertForm");
  const input = document.getElementById("linkInput");
  const btnLabel = document.getElementById("btnLabel");
  const btnSpinner = document.getElementById("btnSpinner");
  const statusText = document.getElementById("statusText");
  const resultName = document.getElementById("resultName");
  const againBtn = document.getElementById("againBtn");
  const wave = document.getElementById("wave");
  const progressWrap = document.getElementById("progressWrap");
  const progressFill = document.getElementById("progressFill");

  let state = "idle"; // idle | converting | done
  let objectUrl = null;
  let fileName = "";

  // Decorative waveform bars (deterministic heights).
  const heights = [10, 18, 26, 14, 32, 22, 38, 28, 16, 34, 24, 40, 20, 30, 12, 36, 26, 18, 33, 23, 15, 29, 21, 12, 27, 17, 24, 11];
  heights.forEach((h, i) => {
    const bar = document.createElement("span");
    bar.className = "bar";
    bar.style.setProperty("--h", h + "px");
    bar.style.setProperty("--d", (i * 0.06).toFixed(2) + "s");
    wave.appendChild(bar);
  });

  function setStatus(msg, kind) {
    statusText.textContent = msg || "";
    statusText.className = "status" + (kind ? " is-" + kind : "");
  }

  function setProgress(p) {
    // p: null = indeterminate, 0…1 = determinate, "hide" = hide bar.
    if (p === "hide") { progressWrap.classList.remove("show"); progressFill.className = "progress-fill"; progressFill.style.width = ""; return; }
    progressWrap.classList.add("show");
    if (p === null) {
      progressFill.className = "progress-fill indeterminate";
      progressFill.style.width = "";
    } else {
      progressFill.className = "progress-fill";
      progressFill.style.width = Math.min(100, Math.round(p * 100)) + "%";
    }
  }

  function setConverting(on) {
    input.disabled = on;
    document.getElementById("convertBtn").disabled = on;
    btnSpinner.classList.toggle("on", on);
    wave.classList.toggle("is-converting", on);
  }

  function resetToIdle(clearInput) {
    state = "idle";
    if (objectUrl) { URL.revokeObjectURL(objectUrl); objectUrl = null; }
    fileName = "";
    resultName.textContent = "";
    againBtn.hidden = true;
    btnLabel.textContent = "Convert to MP3";
    document.title = "VeoConverter — YouTube to MP3";
    setProgress("hide");
    setConverting(false);
    setStatus("");
    input.classList.remove("is-invalid");
    if (clearInput) input.value = "";
  }

  function triggerDownload() {
    if (!objectUrl) return;
    const a = document.createElement("a");
    a.href = objectUrl;
    a.download = fileName;
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    setTimeout(() => a.remove(), 1000);
  }

  async function startConversion(videoId, isAuto) {
    state = "converting";
    setConverting(true);
    btnLabel.textContent = "Converting…";
    resultName.textContent = "";
    againBtn.hidden = true;
    input.classList.remove("is-invalid");
    document.title = "Converting… · VeoConverter";
    setStatus(isAuto ? "Got your link — converting it for you…" : "Converting your video…");
    setProgress(null);

    const videoUrl = canonicalUrl(videoId);
    const onDownloadProgress = (p) => {
      setProgress(p);
      if (p < 1) setStatus("Downloading your MP3… " + Math.round(p * 100) + "%");
    };

    // Attempt order: local backend first (when running), then Cobalt.
    const attempts = [];
    if (CONFIG.localBackend) {
      attempts.push({
        label: "local backend",
        run: () => convertViaLocalBackend(videoId, onDownloadProgress),
      });
    }
    // Two rounds over the Cobalt instances: failures are often transient
    // (rate limits, a busy instance returning an empty tunnel), and the
    // second pass re-shuffles which instance is tried first.
    for (let round = 0; round < 2; round++) {
      for (const instance of instanceList()) {
        attempts.push({
          label: instance.base,
          run: async () => {
            const { tunnelUrl, filename } = await requestConvertUrl(instance, videoUrl);
            setStatus("Downloading your MP3…");
            setProgress(null);
            const blob = await downloadBlob(tunnelUrl, onDownloadProgress);
            return { blob, filename };
          },
        });
      }
    }

    let lastError = null;
    for (const attempt of attempts) {
      try {
        const { blob, filename } = await attempt.run();
        if (objectUrl) URL.revokeObjectURL(objectUrl);
        objectUrl = URL.createObjectURL(blob);
        fileName = sanitizeFilename(filename, videoId);

        state = "done";
        setConverting(false);
        setProgress("hide");
        btnLabel.textContent = "Download again";
        againBtn.hidden = false;
        resultName.textContent = fileName;
        setStatus("Done — your MP3 downloaded.", "ok");
        document.title = "Your MP3 is ready · VeoConverter";
        triggerDownload();
        return;
      } catch (err) {
        // No local backend, empty file, dead instance, blocked video —
        // try the next attempt; only surface an error if all fail.
        lastError = err;
        if (typeof console !== "undefined") console.warn("VeoConverter attempt failed:", attempt.label, err);
        setProgress(null);
        setStatus("Converting your video…");
      }
    }

    state = "idle";
    setConverting(false);
    setProgress("hide");
    btnLabel.textContent = "Convert to MP3";
    document.title = "VeoConverter — YouTube to MP3";
    const reason = lastError && lastError.message ? " (" + String(lastError.message).slice(0, 90) + ")" : "";
    setStatus("Couldn't convert that video — YouTube may be blocking this one for online converters. Please try again in a moment." + reason, "error");
    if (lastError) console.warn("VeoConverter: all attempts failed", lastError);
  }

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (state === "converting") return;
    if (state === "done") { triggerDownload(); return; }
    const id = extractVideoId(input.value);
    if (!id) {
      input.classList.add("is-invalid");
      setStatus("That doesn't look like a YouTube link. Paste a video link and try again.", "error");
      input.focus();
      return;
    }
    startConversion(id, false);
  });

  input.addEventListener("input", () => {
    input.classList.remove("is-invalid");
    if (state === "done") resetToIdle(false);
    if (state === "idle" && statusText.classList.contains("is-error")) setStatus("");
  });

  againBtn.addEventListener("click", () => {
    resetToIdle(true);
    input.focus();
  });

  // Deep-link mode: the app opened us with a video link in the URL.
  // Convert immediately — no click, no questions — and download.
  const deepId = videoIdFromDeepLink(window.location);
  if (deepId) {
    input.value = canonicalUrl(deepId);
    startConversion(deepId, true);
  } else if (window.matchMedia("(pointer: fine)").matches) {
    input.focus({ preventScroll: true });
  }
}

/* Exported for the Node test script; harmless in the browser. */
if (typeof module !== "undefined" && module.exports) {
  module.exports = { extractVideoId, videoIdFromDeepLink, canonicalUrl, sanitizeFilename, filenameFromDisposition };
}
