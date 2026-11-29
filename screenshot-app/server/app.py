"""
Minimal Flask server that stores and serves recent screenshots, plus a small
installable web app (PWA) for viewing them on an iPhone.

Endpoints:
  GET  /                  - no auth; the web app shell (it asks for the key itself)
  GET  /health            - no auth, used for platform health checks
  POST /upload            - requires X-API-Key header; body = raw image bytes
  GET  /screenshot        - requires X-API-Key header; returns the latest image
  GET  /screenshots       - requires X-API-Key header; JSON list, newest first
  GET  /screenshots/<id>  - requires X-API-Key header; returns that image
  POST /screenshots/<id>/text - requires X-API-Key header; body = OCR text (UTF-8)

Images are kept in memory only (no disk persistence), capped at HISTORY_SIZE.
This relies on gunicorn running a single worker so every request sees the same
store. Auth is a single shared secret compared with a constant-time check to
avoid timing attacks.
"""
import hmac
import os
import time
import uuid
from collections import deque

from flask import Flask, Response, abort, jsonify, request, send_from_directory

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

app = Flask(__name__, static_folder=None)

API_SECRET = os.environ.get("API_SECRET", "")
HISTORY_SIZE = max(1, int(os.environ.get("HISTORY_SIZE", "10")))
MAX_TEXT_BYTES = 256 * 1024

# In-memory store of recent screenshots, newest first.
_history = deque(maxlen=HISTORY_SIZE)


def _check_auth():
    if not API_SECRET:
        abort(500, description="Server is misconfigured: API_SECRET is not set.")
    provided = request.headers.get("X-API-Key", "")
    if not hmac.compare_digest(provided, API_SECRET):
        abort(401, description="Invalid or missing API key.")


def _image_response(entry):
    resp = Response(entry["bytes"], mimetype=entry["mimetype"])
    # Contents of a given id never change, but keep it out of shared caches.
    resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    return resp


@app.route("/health", methods=["GET"])
def health():
    return jsonify(status="ok"), 200


@app.route("/upload", methods=["POST"])
def upload():
    _check_auth()
    data = request.get_data()
    if not data:
        abort(400, description="No image data received.")
    entry = {
        "id": uuid.uuid4().hex,
        "bytes": data,
        "mimetype": request.headers.get("Content-Type", "image/png"),
        "uploaded_at": time.time(),
        "text": None,  # OCR text, filled in by a follow-up POST from the uploader
    }
    _history.appendleft(entry)
    return jsonify(status="ok", id=entry["id"], uploaded_at=entry["uploaded_at"]), 200


@app.route("/screenshot", methods=["GET"])
def screenshot():
    _check_auth()
    if not _history:
        abort(404, description="No screenshot has been uploaded yet.")
    entry = _history[0]
    return Response(entry["bytes"], mimetype=entry["mimetype"])


@app.route("/screenshots", methods=["GET"])
def list_screenshots():
    _check_auth()
    items = [
        {
            "id": e["id"],
            "mimetype": e["mimetype"],
            "uploaded_at": e["uploaded_at"],
            "size": len(e["bytes"]),
            "text": e["text"],
        }
        for e in _history
    ]
    resp = jsonify(screenshots=items)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/screenshots/<screenshot_id>", methods=["GET"])
def get_screenshot(screenshot_id):
    _check_auth()
    for entry in _history:
        if entry["id"] == screenshot_id:
            return _image_response(entry)
    abort(404, description="That screenshot is no longer available.")


@app.route("/screenshots/<screenshot_id>/text", methods=["POST"])
def set_screenshot_text(screenshot_id):
    _check_auth()
    data = request.get_data()
    if len(data) > MAX_TEXT_BYTES:
        abort(413, description="OCR text is too large.")
    for entry in _history:
        if entry["id"] == screenshot_id:
            entry["text"] = data.decode("utf-8", errors="replace")
            return jsonify(status="ok"), 200
    abort(404, description="That screenshot is no longer available.")


# --- Device registry ---------------------------------------------------------
# Lets machines on networks that hand out changing IPs (the NUC) say where they
# are, so the PC and phone can find them. POST needs the full API_SECRET; GET
# accepts a read-only key derived from it (HMAC "device-read"), so clients that
# only look up addresses (the phone app) never hold the key to the screenshots.
# Kept in memory like everything else: devices re-report every few minutes.

_devices = {}
_DEVICE_NAME_OK = set("abcdefghijklmnopqrstuvwxyz0123456789-_")


def _device_read_key():
    return hmac.new(API_SECRET.encode(), b"device-read", "sha256").hexdigest()[:40]


def _check_device_read():
    if not API_SECRET:
        abort(500, description="Server is misconfigured: API_SECRET is not set.")
    provided = request.headers.get("X-API-Key", "")
    if not (hmac.compare_digest(provided, API_SECRET) or hmac.compare_digest(provided, _device_read_key())):
        abort(401, description="Invalid or missing API key.")


def _device_name(name):
    name = name.lower()
    if not name or len(name) > 40 or not set(name) <= _DEVICE_NAME_OK:
        abort(400, description="Bad device name.")
    return name


@app.route("/device/<name>", methods=["POST"])
def report_device(name):
    _check_auth()
    name = _device_name(name)
    data = request.get_json(silent=True) or {}
    ip = str(data.get("ip", ""))
    parts = ip.split(".")
    if len(parts) != 4 or not all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
        abort(400, description="Expected {\"ip\": \"a.b.c.d\"}.")
    if name not in _devices and len(_devices) >= 20:
        abort(413, description="Too many devices.")
    prev = _devices.get(name, {})
    _devices[name] = {
        "ip": ip,
        "updated": time.time(),
        "changed": prev.get("changed", time.time()) if prev.get("ip") == ip else time.time(),
    }
    return jsonify(_devices[name]), 200


@app.route("/device/<name>", methods=["GET"])
def get_device(name):
    _check_device_read()
    entry = _devices.get(_device_name(name))
    if not entry:
        abort(404, description="That device hasn't reported in yet.")
    resp = jsonify(entry)
    resp.headers["Cache-Control"] = "no-store"
    return resp


# --- NUC dashboard -----------------------------------------------------------
# The NUC POSTs a JSON snapshot (system sensors + the fox pet's state) every
# ~30 s and a small JPEG of its screen. /nuc is the page; /nuc/data and
# /nuc/frame need the read-only key (same one as GET /device), so the page never
# holds the write key. In memory only, like everything else here.

_nuc = {"latest": None, "frame": None, "frame_at": 0.0}
_nuc_hist = deque(maxlen=240)  # ~2 h of (t, cpu_temp, load1, mem_pct)
MAX_NUC_JSON = 64 * 1024
MAX_NUC_FRAME = 400 * 1024


@app.route("/nuc/report", methods=["POST"])
def nuc_report():
    _check_auth()
    raw = request.get_data()
    if len(raw) > MAX_NUC_JSON:
        abort(413, description="Snapshot too large.")
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400, description="Expected a JSON object.")
    hist = data.pop("history", None)
    if isinstance(hist, list) and not _nuc_hist:  # server restarted: the NUC re-seeds the graphs
        for row in hist[-240:]:
            if isinstance(row, list) and len(row) == 4:
                _nuc_hist.append(row)
    data["received"] = time.time()
    _nuc["latest"] = data
    sysd = data.get("system") or {}
    _nuc_hist.append([
        data["received"], sysd.get("cpu_temp_c"), (sysd.get("load") or [None])[0], sysd.get("mem_pct"),
    ])
    return jsonify(status="ok"), 200


@app.route("/nuc/frame", methods=["POST"])
def nuc_frame_upload():
    _check_auth()
    data = request.get_data()
    if not data or len(data) > MAX_NUC_FRAME:
        abort(400, description="Missing or oversized frame.")
    _nuc["frame"], _nuc["frame_at"] = data, time.time()
    return jsonify(status="ok"), 200


@app.route("/nuc/data", methods=["GET"])
def nuc_data():
    _check_device_read()
    if not _nuc["latest"]:
        abort(404, description="The NUC hasn't reported yet.")
    resp = jsonify(latest=_nuc["latest"], history=list(_nuc_hist), frame_at=_nuc["frame_at"], now=time.time())
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/nuc/frame", methods=["GET"])
def nuc_frame():
    _check_device_read()
    if not _nuc["frame"]:
        abort(404, description="No frame yet.")
    resp = Response(_nuc["frame"], mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/nuc", methods=["GET"])
def nuc_page():
    resp = send_from_directory(STATIC_DIR, "nuc.html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


# --- Web app (PWA) -----------------------------------------------------------

@app.route("/", methods=["GET"])
def index():
    resp = send_from_directory(STATIC_DIR, "index.html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/<path:filename>", methods=["GET"])
def static_files(filename):
    mimetypes = {
        "manifest.webmanifest": "application/manifest+json",
        "icon-180.png": "image/png",
        "icon-512.png": "image/png",
    }
    if filename not in mimetypes:
        abort(404)
    return send_from_directory(STATIC_DIR, filename, mimetype=mimetypes[filename])


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
