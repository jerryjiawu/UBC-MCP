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
  POST /study/ping        - no auth; study dashboard heartbeat, returns how many are online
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
    if not (hmac.compare_digest(provided, API_SECRET) or hmac.compare_digest(provided, _device_read_key())
            or hmac.compare_digest(provided, _control_key())):  # the control key may also look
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


# --- NUC remote control --------------------------------------------------------
# The dashboard queues commands; the NUC (nuc_report.py) polls /nuc/commands with
# the full secret, runs each against the fox's local API and posts the result.
# Queuing needs the *control* key (HMAC "nuc-control" of API_SECRET), so the
# read-only viewer key can look but not touch. Only an allowlist of operations
# with validated arguments is accepted; nothing here can run arbitrary commands.

_cmds = {}  # id -> {op, args, status: queued|sent|done|expired, created, result}
_ACTIVITIES = {"sleep", "shower", "wash_hands", "use_toilet", "use_computer", "wander", "rest"}
_SIMPLE_OPS = {"pet", "think_now", "pause", "resume", "stop_activity", "emergency_stop", "clear_emergency"}
CMD_TTL = 120  # seconds a command may wait for the NUC before it expires


def _control_key():
    return hmac.new(API_SECRET.encode(), b"nuc-control", "sha256").hexdigest()[:40]


def _check_control():
    if not API_SECRET:
        abort(500, description="Server is misconfigured: API_SECRET is not set.")
    provided = request.headers.get("X-API-Key", "")
    if not (hmac.compare_digest(provided, API_SECRET) or hmac.compare_digest(provided, _control_key())):
        abort(401, description="This key can't control the NUC.")


def _validate_command(data):
    op = data.get("op")
    if op in _SIMPLE_OPS:
        return op, {}
    if op == "chat":
        text = str(data.get("text", "")).strip()
        if not 0 < len(text) <= 500:
            abort(400, description="Message must be 1-500 characters.")
        return op, {"text": text}
    if op == "send_to":
        if data.get("activity") not in _ACTIVITIES:
            abort(400, description="Unknown activity.")
        return op, {"activity": data["activity"]}
    if op == "screen":
        if data.get("mode") not in ("relax", "study", "btop"):
            abort(400, description="Unknown screen mode.")
        return op, {"mode": data["mode"]}
    if op in ("approve", "deny", "purchase_bought"):
        return op, {"id": _safe_id(data.get("id"))}
    if op == "purchase":
        return op, {"id": _safe_id(data.get("id")), "approve": data.get("approve") is True, "note": str(data.get("note") or "")[:140]}
    if op == "give_money":
        amount = _money(data.get("amount"), 0.01, 500)
        kind = data.get("kind", "gift")
        if kind not in ("gift", "tip", "payment"):
            abort(400, description="Unknown kind of money.")
        ref = str(data.get("ref") or "")[:200]
        if ref and not _FILE_PATH_RE.match(ref):
            abort(400, description="Bad reference.")
        return op, {"amount": amount, "kind": kind, "note": str(data.get("note") or "")[:140], "ref": ref}
    if op == "set_allowance":
        wd = data.get("weekday", 1)
        if not isinstance(wd, int) or not 0 <= wd <= 6:
            abort(400, description="Weekday must be 0-6.")
        return op, {"amount": _money(data.get("amount"), 0, 100), "weekday": wd}
    abort(400, description="Unknown operation.")


def _safe_id(v):
    v = str(v or "")
    if not 0 < len(v) <= 64 or not set(v) <= set("abcdefghijklmnopqrstuvwxyz0123456789-_"):
        abort(400, description="Bad id.")
    return v


def _money(v, lo, hi):
    try:
        v = round(float(v), 2)
    except (TypeError, ValueError):
        abort(400, description="Amount must be a number.")
    if not lo <= v <= hi or v != v:
        abort(400, description=f"Amount must be between {lo} and {hi} CAD.")
    return v


def _expire_commands():
    now = time.time()
    for c in _cmds.values():
        if c["status"] == "queued" and now - c["created"] > CMD_TTL:
            c.update(status="expired", result={"ok": False, "error": "the NUC didn't pick this up in time"})
    for cid in sorted(_cmds, key=lambda k: _cmds[k]["created"])[:-50]:  # keep the last 50
        del _cmds[cid]


@app.route("/nuc/control", methods=["GET"])
def nuc_control_check():
    _check_control()
    return jsonify(ok=True)


@app.route("/nuc/control", methods=["POST"])
def nuc_control():
    _check_control()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400, description="Expected a JSON object.")
    op, args = _validate_command(data)
    _expire_commands()
    if sum(c["status"] == "queued" for c in _cmds.values()) >= 20:
        abort(429, description="Too many commands waiting for the NUC.")
    cid = uuid.uuid4().hex[:16]
    _cmds[cid] = {"id": cid, "op": op, "args": args, "status": "queued", "created": time.time(), "result": None}
    return jsonify(id=cid), 200


@app.route("/nuc/control/<cid>", methods=["GET"])
def nuc_control_status(cid):
    _check_control()
    _expire_commands()
    c = _cmds.get(cid)
    if not c:
        abort(404, description="Unknown command.")
    resp = jsonify(status=c["status"], op=c["op"], result=c["result"])
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/nuc/commands", methods=["GET"])
def nuc_commands():
    _check_auth()  # the NUC itself (full secret)
    _expire_commands()
    out = []
    for c in sorted(_cmds.values(), key=lambda c: c["created"]):
        if c["status"] == "queued":
            c["status"] = "sent"
            out.append({"id": c["id"], "op": c["op"], "args": c["args"]})
    resp = jsonify(commands=out)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/nuc/commands/<cid>/result", methods=["POST"])
def nuc_command_result(cid):
    _check_auth()
    c = _cmds.get(cid)
    if not c:
        abort(404, description="Unknown command.")
    raw = request.get_data()
    if len(raw) > 16 * 1024:
        abort(413, description="Result too large.")
    data = request.get_json(silent=True)
    c.update(status="done", result=data if isinstance(data, dict) else {"ok": False, "error": "bad result"})
    return jsonify(status="ok"), 200


# --- Fennel's creations ----------------------------------------------------------
# The NUC posts a manifest of the fox's workspace (path, size, mtime, sha1) and uploads the
# small text files whose content we don't have yet. The dashboard reads them with the viewer
# key. Content is always served as text/plain + nosniff + a sandbox CSP: the page renders
# it itself (SVG as an <img>, HTML in a sandboxed iframe), never as an active document here.
import re as _re
_FILE_PATH_RE = _re.compile(r"^(?!/)(?!.*\.\.)(?!.*(^|/)\.)[A-Za-z0-9 _\-./()]{1,200}$")
_FILE_EXTS = (".svg", ".html", ".htm", ".css", ".js", ".md", ".txt", ".py", ".json")
MAX_FILE = 300 * 1024
MAX_FILES_TOTAL = 12 * 1024 * 1024
_files = {"manifest": [], "content": {}}  # content: path -> (sha, bytes)


@app.route("/nuc/files/manifest", methods=["POST"])
def nuc_files_manifest():
    _check_auth()
    data = request.get_json(silent=True) or {}
    rows = data.get("files")
    if not isinstance(rows, list) or len(rows) > 1000:
        abort(400, description="Expected {files: [...]} (at most 1000).")
    manifest = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        p, sha = str(r.get("path", "")), str(r.get("sha", ""))
        if not _FILE_PATH_RE.match(p) or not p.lower().endswith(_FILE_EXTS) or not _re.fullmatch(r"[0-9a-f]{40}", sha):
            continue
        manifest.append({"path": p, "sha": sha, "size": int(r.get("size") or 0), "mtime": float(r.get("mtime") or 0)})
    _files["manifest"] = manifest
    keep = {m["path"] for m in manifest}
    for p in list(_files["content"]):
        if p not in keep:
            del _files["content"][p]
    need = [m["path"] for m in sorted(manifest, key=lambda m: -m["mtime"])
            if m["size"] <= MAX_FILE and _files["content"].get(m["path"], (None,))[0] != m["sha"]]
    return jsonify(need=need[:20]), 200


@app.route("/nuc/files/content", methods=["POST"])
def nuc_files_upload():
    _check_auth()
    p, sha = request.args.get("path", ""), request.args.get("sha", "")
    entry = next((m for m in _files["manifest"] if m["path"] == p and m["sha"] == sha), None)
    if not entry:
        abort(409, description="Not in the current manifest.")
    data = request.get_data()
    if len(data) > MAX_FILE:
        abort(413, description="File too large.")
    import hashlib
    if hashlib.sha1(data).hexdigest() != sha:
        abort(400, description="Checksum mismatch.")
    total = sum(len(v[1]) for k, v in _files["content"].items() if k != p)
    if total + len(data) > MAX_FILES_TOTAL:
        abort(507, description="Gallery storage is full.")
    _files["content"][p] = (sha, data)
    return jsonify(status="ok"), 200


@app.route("/nuc/files", methods=["GET"])
def nuc_files_list():
    _check_device_read()
    items = [{**m, "stored": _files["content"].get(m["path"], (None,))[0] == m["sha"]} for m in _files["manifest"]]
    resp = jsonify(files=sorted(items, key=lambda m: -m["mtime"]))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/nuc/files/content", methods=["GET"])
def nuc_files_get():
    _check_device_read()
    got = _files["content"].get(request.args.get("path", ""))
    if not got:
        abort(404, description="Not synced yet.")
    resp = Response(got[1], mimetype="text/plain")
    resp.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                         "Content-Security-Policy": "sandbox; default-src 'none'"})
    return resp


@app.route("/nuc", methods=["GET"])
def nuc_page():
    resp = send_from_directory(STATIC_DIR, "nuc.html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


# --- Study dashboard presence --------------------------------------------------
# Each study dashboard POSTs {"id": <random 32-hex id>} every 10 s and gets back how
# many dashboards pinged recently. No key: other people run the dashboard, so it can't
# hold a secret. Ids are random and only kept in memory until they go quiet.

_study = {}  # id -> time of last ping (monotonic)
STUDY_TTL = 90  # seconds: browsers slow hidden tabs to one ping a minute
MAX_STUDY = 2000


@app.route("/study/ping", methods=["POST"])
def study_ping():
    if (request.content_length or 0) > 1024:
        abort(413, description="Ping too large.")
    data = request.get_json(silent=True)
    cid = data.get("id") if isinstance(data, dict) else None
    if not isinstance(cid, str) or not _re.fullmatch(r"[0-9a-f]{32}", cid):
        abort(400, description="Expected {\"id\": <32 hex characters>}.")
    now = time.monotonic()
    for k in [k for k, t in _study.items() if now - t > STUDY_TTL]:
        _study.pop(k, None)
    if cid in _study or len(_study) < MAX_STUDY:
        _study[cid] = now
    resp = jsonify(online=len(_study))
    resp.headers["Cache-Control"] = "no-store"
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
