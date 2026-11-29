"""WATCHDOG screen time (background service; MCP Mommy runs it as "screentime-sync").

PC:    every 5 s, looks at the foreground window (app + title). Time on distracting
       apps/sites counts, unless you've been idle (no keyboard/mouse) for 3+ minutes.
Phone: the WATCHDOG phone app uploads today's per-app usage to the NUC every 10 min;
       this pulls it over SSH (~/watchdog/private/phone_usage.json).

Every 10 minutes, PC + phone distraction time is added up, and for every full
SCREENTIME_BLOCK_MIN (30) minutes the Habitica habit "Procrastinated / doomscrolled
30+ min" gets one "-". Nothing is deducted twice. Today's numbers are kept in
%LOCALAPPDATA%\\Watchdog\\screentime.json, which the WATCHDOG window shows.

    python watchdog_app/screentime.py            run (loop)
    python watchdog_app/screentime.py --status   print today's numbers and exit

.env (optional): SCREENTIME_PC=off (count phone only), SCREENTIME_BLOCK_MIN=30,
SCREENTIME_EXTRA=<regex for app/title>,
SCREENTIME_EXTRA_APPS=<comma-separated phone package names>
"""
import ctypes
import ctypes.wintypes as wt
import datetime as dt
import json
import os
import re
import sys
import time

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(APP_DIR)
sys.path[:0] = [APP_DIR, ROOT]

import fitness  # noqa: E402  (.env access + Habitica client)

STATE_DIR = os.path.join(os.getenv("LOCALAPPDATA") or os.path.expanduser("~"), "Watchdog")
DATA_PATH = os.path.join(STATE_DIR, "screentime.json")
PHONE_REMOTE = "watchdog/private/phone_usage.json"  # relative to the NUC home dir

SAMPLE_S = 5
IDLE_LIMIT_S = 180
SYNC_S = 600
HABIT_TEXT = "procrastinated / doomscrolled 30+ min"

# PC: matched (case-insensitive) against "<process.exe> <window title>"
PC_DISTRACTIONS = {
    "YouTube": r"youtube",
    "Reddit": r"reddit",
    "TikTok": r"tiktok",
    "Instagram": r"instagram",
    "X / Twitter": r"twitter|/ x\b| on x\b|x\.com",
    "Facebook": r"facebook",
    "Netflix": r"netflix",
    "Twitch": r"twitch",
    "Streaming": r"crunchyroll|disney\+|prime video|hulu",
    "Games": r"\bsteam\.exe|epicgameslauncher|riotclient|league of legends|minecraft|valorant|roblox",
}

# Phone: Android package -> category
PHONE_DISTRACTIONS = {
    "com.google.android.youtube": "YouTube", "app.revanced.android.youtube": "YouTube",
    "com.reddit.frontpage": "Reddit",
    "com.zhiliaoapp.musically": "TikTok", "com.ss.android.ugc.trill": "TikTok",
    "com.instagram.android": "Instagram", "com.instagram.barcelona": "Threads",
    "com.twitter.android": "X / Twitter", "com.facebook.katana": "Facebook",
    "com.snapchat.android": "Snapchat", "com.pinterest": "Pinterest",
    "com.netflix.mediaclient": "Netflix", "tv.twitch.android.app": "Twitch",
    "com.crunchyroll.crunchyroid": "Streaming", "com.disney.disneyplus": "Streaming",
    "com.amazon.avod.thirdpartyclient": "Streaming",
}

user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


# ---------------------------------------------------------------- PC sampling
class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


def idle_seconds():
    info = _LASTINPUTINFO(ctypes.sizeof(_LASTINPUTINFO), 0)
    user32.GetLastInputInfo(ctypes.byref(info))
    # GetTickCount wraps every ~49 days just like dwTime, so the unsigned difference is right
    return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0


def foreground():
    """-> (process exe name, window title) of the active window, or ("", "")."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "", ""
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    exe = ""
    h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        path = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, path, ctypes.byref(size)):
            exe = os.path.basename(path.value)
        kernel32.CloseHandle(h)
    return exe, buf.value


def _pc_rules():
    rules = {k: re.compile(v, re.I) for k, v in PC_DISTRACTIONS.items()}
    extra = fitness.env().get("SCREENTIME_EXTRA")
    if extra:
        rules["Other"] = re.compile(extra, re.I)
    return rules


def classify_pc(exe, title, rules):
    text = f"{exe} {title}"
    return next((name for name, rx in rules.items() if rx.search(text)), None)


# ---------------------------------------------------------------- phone
def _phone_rules():
    rules = dict(PHONE_DISTRACTIONS)
    for pkg in fitness.env().get("SCREENTIME_EXTRA_APPS", "").split(","):
        if pkg.strip():
            rules[pkg.strip()] = "Other"
    return rules


def fetch_phone_usage():
    """Today's phone minutes per distraction category, read from the NUC over SSH.
    -> ({category: minutes}, uploaded_at) ; ({}, None) if there's nothing for today."""
    import paramiko
    import watchdog_app as wd  # reuse WATCHDOG's NUC SSH settings

    host, port, user, password = wd._ssh_config()
    client = paramiko.SSHClient()
    if os.path.exists(wd.KNOWN_HOSTS):
        client.load_host_keys(wd.KNOWN_HOSTS)
    client.set_missing_host_key_policy(paramiko.RejectPolicy())  # the NUC's key is already known
    client.connect(host, port=port, username=user, password=password or None,
                   look_for_keys=not password, allow_agent=not password, timeout=10)
    try:
        sftp = client.open_sftp()
        try:
            with sftp.open(PHONE_REMOTE, "r") as fh:
                data = json.loads(fh.read(256 * 1024).decode("utf-8"))
        except FileNotFoundError:
            return {}, None
        finally:
            sftp.close()
    finally:
        client.close()
    if data.get("date") != dt.date.today().isoformat():
        return {}, data.get("updated")
    rules, per = _phone_rules(), {}
    for pkg, minutes in (data.get("apps") or {}).items():
        cat = rules.get(pkg)
        if cat:
            per[cat] = per.get(cat, 0.0) + float(minutes)
    return {k: round(v, 1) for k, v in per.items()}, data.get("updated")


# ---------------------------------------------------------------- state
def load():
    try:
        with open(DATA_PATH, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        d = {}
    if d.get("date") != dt.date.today().isoformat():  # new day: start fresh
        d = {"date": dt.date.today().isoformat(), "pc_sec": {}, "pc_active_sec": 0,
             "phone_min": {}, "phone_updated": None, "deducted": 0}
    return d


def save(d):
    os.makedirs(STATE_DIR, exist_ok=True)
    d["saved"] = time.time()
    tmp = DATA_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(d, fh)
    os.replace(tmp, DATA_PATH)


def pc_enabled():
    return (fitness.env().get("SCREENTIME_PC") or "on").lower() not in ("off", "0", "false", "no")


def totals(d):
    """-> (pc_min, phone_min, total_min, {category: minutes, PC and phone combined})"""
    per = {}
    pc_on = pc_enabled()
    for k, s in (d["pc_sec"].items() if pc_on else ()):
        per[k] = per.get(k, 0) + s / 60
    for k, m in d["phone_min"].items():
        per[k] = per.get(k, 0) + m
    pc = sum(d["pc_sec"].values()) / 60 if pc_on else 0.0
    phone = sum(d["phone_min"].values())
    return round(pc, 1), round(phone, 1), round(pc + phone, 1), \
        {k: round(v, 1) for k, v in sorted(per.items(), key=lambda kv: -kv[1])}


# ---------------------------------------------------------------- Habitica
def _habit():
    hid = fitness.env().get("HABITICA_SCREENTIME_HABIT_ID")
    if hid:
        try:
            return fitness._habitica("GET", f"/tasks/{hid}")
        except RuntimeError:
            pass
    for t in fitness._habitica("GET", "/tasks/user", params={"type": "habits"}):
        if t["text"].strip().lower() == HABIT_TEXT:
            fitness.set_key(fitness.ENV_PATH, "HABITICA_SCREENTIME_HABIT_ID", t["id"], quote_mode="always")
            return t
    raise RuntimeError(f'Habitica habit "{HABIT_TEXT}" not found')


def deduct(d):
    """Tap '-' once per full block of distraction not yet deducted today."""
    block = float(fitness.env().get("SCREENTIME_BLOCK_MIN") or 30)
    pc, phone, total, per = totals(d)
    owed = int(total // block) - d["deducted"]
    h = _habit()
    breakdown = ", ".join(f"{k} {v:.0f}" for k, v in per.items()) or "nothing yet"
    note = (f"Auto (WATCHDOG): {total:.0f} min distracted today - PC {pc:.0f}, phone {phone:.0f} "
            f"({breakdown}). One - per {block:.0f} min. You can still tap - yourself.")
    if h.get("notes") != note:
        fitness._habitica("PUT", f"/tasks/{h['id']}", json={"notes": note})
    for _ in range(max(owed, 0)):
        fitness._habitica("POST", f"/tasks/{h['id']}/score/down")
        d["deducted"] += 1
        save(d)
        log(f"deducted: {total:.0f} min distracted today ({breakdown})")


# ---------------------------------------------------------------- loop
def main():
    if "--status" in sys.argv:
        d = load()
        pc, phone, total, per = totals(d)
        print(json.dumps({"date": d["date"], "pc_min": pc, "phone_min": phone, "total_min": total,
                          "by_category": per, "deducted": d["deducted"],
                          "pc_active_min": round(d["pc_active_sec"] / 60, 1)}, indent=1))
        return
    log("screen-time tracking started (PC every %ds, sync every %d min)" % (SAMPLE_S, SYNC_S // 60))
    d, rules = load(), _pc_rules()
    last_sync = last_save = 0.0
    while True:
        now = time.time()
        if d["date"] != dt.date.today().isoformat():
            d = load()
        try:
            if idle_seconds() < IDLE_LIMIT_S:
                d["pc_active_sec"] += SAMPLE_S
                cat = classify_pc(*foreground(), rules) if pc_enabled() else None
                if cat:
                    d["pc_sec"][cat] = d["pc_sec"].get(cat, 0) + SAMPLE_S
        except Exception as exc:  # locked screen / secure desktop: just skip the sample
            log(f"sample skipped: {type(exc).__name__}: {exc}")
        if now - last_save >= 60:
            save(d)
            last_save = now
        if now - last_sync >= SYNC_S:
            last_sync = now
            rules = _pc_rules()  # pick up .env changes
            try:
                d["phone_min"], d["phone_updated"] = fetch_phone_usage()
            except Exception as exc:
                log(f"phone usage unavailable: {type(exc).__name__}: {exc}")
            try:
                deduct(d)
            except Exception as exc:
                log(f"Habitica sync failed: {type(exc).__name__}: {exc}")
            save(d)
            pc, phone, total, _ = totals(d)
            log(f"today: {total:.0f} min distracted (PC {pc:.0f}, phone {phone:.0f}), {d['deducted']} deduction(s)")
        time.sleep(SAMPLE_S)


if __name__ == "__main__":
    main()
