#!/usr/bin/env python3
"""WATCHDOG signal server (runs on the NUC).

GET:  serves ~/watchdog/public read-only on port 8787 (state.json for the phone's
      lockdown, the APK). No directory listings; nothing outside that folder.
POST /phone_usage: the WATCHDOG phone app uploads today's per-app usage. Requires
      the header  X-Watchdog-Token: <contents of ~/watchdog/token>. Stored in
      ~/watchdog/private/phone_usage.json, which is NOT served -- the PC reads it
      over SSH. Installed by install_signal_server.sh.
"""
import functools
import hmac
import http.server
import json
import os

HOME = os.path.expanduser("~/watchdog")
ROOT = os.path.join(HOME, "public")
PRIVATE = os.path.join(HOME, "private")
TOKEN_FILE = os.path.join(HOME, "token")
PORT = int(os.environ.get("WATCHDOG_PORT", "8787"))
MAX_BODY = 64 * 1024


def _token():
    try:
        with open(TOKEN_FILE, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


class Handler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def list_directory(self, path):  # no directory listings
        self.send_error(404)
        return None

    def log_message(self, *args):  # quiet: the phone polls every few seconds
        pass

    def do_POST(self):
        if self.path.split("?")[0] != "/phone_usage":
            return self.send_error(404)
        expected = _token()
        given = self.headers.get("X-Watchdog-Token", "")
        if not expected or not hmac.compare_digest(given, expected):
            return self.send_error(403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.send_error(400)
        if not 0 < length <= MAX_BODY:
            return self.send_error(413)
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("apps"), dict):
                raise ValueError("expected {date, updated, apps:{package: minutes}}")
            apps = {str(k)[:200]: round(float(v), 2) for k, v in list(data["apps"].items())[:500]}
            clean = {"date": str(data.get("date", ""))[:10], "updated": float(data.get("updated", 0)), "apps": apps}
        except (ValueError, TypeError, UnicodeDecodeError):
            return self.send_error(400)
        os.makedirs(PRIVATE, mode=0o700, exist_ok=True)
        tmp = os.path.join(PRIVATE, "phone_usage.json.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(clean, fh)
        os.replace(tmp, os.path.join(PRIVATE, "phone_usage.json"))
        self.send_response(204)
        self.end_headers()


CLOUD_FILE = os.path.join(HOME, "cloud.json")  # {"url": "https://...", "key": "<API_SECRET>"}, chmod 600
REPORT_EVERY_S = 60       # check the IP this often
HEARTBEAT_S = 10 * 60     # re-report even if unchanged (the cloud store is in-memory)


def local_ip():
    """This machine's LAN address (the one used to reach the internet). No packet is sent."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("1.1.1.1", 80))
        return s.getsockname()[0]
    finally:
        s.close()


def report_ip_forever():
    """Tell the cloud server (screenshot-app) our IP whenever it changes, so the PC
    and phone can find us after the network hands out a new address."""
    import time
    import urllib.request
    last_ip, last_sent = None, 0.0
    while True:
        try:
            with open(CLOUD_FILE, encoding="utf-8") as fh:
                cloud = json.load(fh)
            ip = local_ip()
            if ip != last_ip or time.time() - last_sent > HEARTBEAT_S:
                req = urllib.request.Request(
                    cloud["url"].rstrip("/") + "/device/nuc", method="POST",
                    data=json.dumps({"ip": ip}).encode(),
                    headers={"Content-Type": "application/json", "X-API-Key": cloud["key"]})
                urllib.request.urlopen(req, timeout=15).close()
                last_ip, last_sent = ip, time.time()
        except Exception:
            pass  # offline / no cloud.json yet: try again next round
        time.sleep(REPORT_EVERY_S)


if __name__ == "__main__":
    import threading
    threading.Thread(target=report_ip_forever, daemon=True).start()
    os.makedirs(ROOT, exist_ok=True)
    http.server.ThreadingHTTPServer(
        ("0.0.0.0", PORT), functools.partial(Handler, directory=ROOT)
    ).serve_forever()
