"""Keep this PC pointed at the NUC when its IP changes.

The NUC reports its LAN IP to the screenshot-app cloud server (POST /device/nuc).
This looks it up every 2 minutes and, if it moved, updates SSH_HOST in .env --
which everything here (ssh-mcp, WATCHDOG lights/phone signal, screen time) reads
fresh on each connection.

Safety: a new address is only accepted if the machine there presents the NUC's
SSH host key (already trusted in .ssh_known_hosts). That key is then recorded for
the new address too, so strict host-key checking keeps working.

MCP Mommy runs this as "nuc-locator".   One check: python nuc_locator.py --once
Cloud server URL/key come from screenshot-app/windows-uploader/.env.
"""
import os
import socket
import sys
import time

import paramiko
import requests
from dotenv import dotenv_values, set_key

ROOT = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(ROOT, ".env")
CLOUD_ENV = os.path.join(ROOT, "screenshot-app", "windows-uploader", ".env")
KNOWN_HOSTS = os.path.join(ROOT, ".ssh_known_hosts")
DEVICE = "nuc"
POLL_S = 120


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def cloud():
    """(server url, API secret) of the screenshot-app server."""
    raw = open(CLOUD_ENV, encoding="utf-8-sig").read()  # file has a BOM
    env = {k.strip(): v.strip().strip('"') for k, v in (l.split("=", 1) for l in raw.splitlines() if "=" in l)}
    return env["SERVER_URL"].rstrip("/"), env["API_SECRET"]


def reported_ip():
    url, key = cloud()
    r = requests.get(f"{url}/device/{DEVICE}", headers={"X-API-Key": key}, timeout=15)
    if r.status_code == 404:
        return None  # NUC hasn't reported since the server last restarted
    r.raise_for_status()
    return r.json()["ip"]


def host_key_at(ip, port=22):
    t = paramiko.Transport(socket.create_connection((ip, port), timeout=8))
    try:
        t.start_client(timeout=8)
        return t.get_remote_server_key()
    finally:
        t.close()


def trusted_nuc_keys(current_host):
    """Host keys we already trust for the NUC (stored under its known address(es))."""
    kh = paramiko.HostKeys(KNOWN_HOSTS) if os.path.exists(KNOWN_HOSTS) else paramiko.HostKeys()
    keys = []
    entry = kh.lookup(current_host)
    if entry:
        keys.extend(entry.values())
    return kh, keys


def check_once():
    """-> 'unchanged' | 'updated <old> -> <new>' | 'no report' ; raises on errors."""
    env = dotenv_values(ENV_PATH)
    current = (env.get("SSH_HOST") or "").strip()
    port = int((env.get("SSH_PORT") or "22").strip() or 22)
    ip = reported_ip()
    if not ip:
        return "no report"
    if ip == current:
        return "unchanged"
    kh, trusted = trusted_nuc_keys(current)
    if not trusted:
        raise RuntimeError(f"no trusted host key for {current}; refusing to switch to {ip} unverified")
    key = host_key_at(ip, port)
    if not any(key == t for t in trusted):
        raise RuntimeError(f"{ip} does not present the NUC's host key; NOT switching (spoofed or stale report?)")
    kh.add(ip, key.get_name(), key)
    kh.save(KNOWN_HOSTS)
    set_key(ENV_PATH, "SSH_HOST", ip, quote_mode="always")
    return f"updated {current} -> {ip}"


def main():
    if "--once" in sys.argv:
        print(check_once())
        return
    log(f"watching for NUC IP changes (every {POLL_S // 60} min)")
    last = None
    while True:
        try:
            result = check_once()
        except Exception as exc:
            result = f"check failed: {type(exc).__name__}: {exc}"
        if result != last or result.startswith("updated"):
            log(result)
            last = result
        time.sleep(POLL_S)


if __name__ == "__main__":
    main()
