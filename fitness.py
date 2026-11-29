"""Garmin -> Habitica cardio tracker.

Reads your activities from the Garmin Connect Personal API and, once today's
activity minutes add up to the goal (FITNESS_CARDIO_GOAL_MIN, 45), checks off the
Habitica daily ("45 min cardio"). By default every recorded activity counts,
walks included (FITNESS_COUNT=all). FITNESS_COUNT=intense counts only time at
jogging effort or harder (heart-rate zone FITNESS_MIN_ZONE+, default 3).

Run as a loop (MCP Mommy starts it as "fitness-sync"):   python fitness.py
One pass and exit:                                       python fitness.py --once

.env:
    GARMIN_PERSONAL_API_KEY=...      Garmin Connect -> Personal API key (expires; see Garmin)
    HABITICA_USER_ID / HABITICA_API_TOKEN   (already used by habitica_mcp.py)
    HABITICA_CARDIO_TASK_ID=...      optional; created automatically if missing
    FITNESS_CARDIO_GOAL_MIN=30       optional
    FITNESS_COUNT=all                optional; "all" activity minutes, or "intense" (HR zone)
    FITNESS_MIN_ZONE=3               optional; with FITNESS_COUNT=intense, lowest zone that counts
"""
import base64
import datetime as dt
import json
import os
import re
import sys
import time

import requests
from dotenv import dotenv_values, set_key

ROOT = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(ROOT, ".env")
HISTORY_PATH = os.path.join(ROOT, "exercise_history.json")

GARMIN = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
ACTIVITIES_PATH = "/activitylist-service/activities/search/activities"
HABITICA = "https://habitica.com/api/v3"

POLL_SECONDS = 15 * 60

# Garmin activityType.typeKey fragments that count as cardio (walking deliberately not)
CARDIO_HINTS = ("run", "cycl", "bik", "ride", "swim", "row", "elliptical", "stair", "hiit",
                "cardio", "hik", "jump_rope", "ski", "paddl", "kayak", "skat", "spin")


def env():
    return {k: (v or "").strip() for k, v in dotenv_values(ENV_PATH).items()}


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


# ---------------------------------------------------------------- Garmin
class Garmin:
    def __init__(self):
        self._token, self._exp, self._key = None, 0.0, None

    def _bearer(self):
        key = env().get("GARMIN_PERSONAL_API_KEY")
        if not key:
            raise RuntimeError("GARMIN_PERSONAL_API_KEY is not set in .env")
        # tokens last 24h (no refresh tokens): reuse until an hour before expiry
        if self._token and key == self._key and self._exp - time.time() > 3600:
            return self._token
        r = requests.post(GARMIN + TOKEN_PATH, headers={"Accept": "*/*", "Authorization": f"ApiKey {key}"}, timeout=30)
        if r.status_code in (401, 403):
            raise RuntimeError("Garmin rejected the API key (expired or deleted?) - make a new one in Garmin Connect")
        r.raise_for_status()
        tok = r.text.strip()
        part = tok.split(".")[1]
        self._exp = float(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["exp"])
        self._token, self._key = tok, key
        return tok

    def activities(self, start: dt.date, end: dt.date, limit=100):
        r = requests.get(GARMIN + ACTIVITIES_PATH, timeout=30,
                         headers={"Authorization": f"Bearer {self._bearer()}", "Accept": "application/json"},
                         params={"start": 0, "limit": limit, "startDate": start.isoformat(), "endDate": end.isoformat()})
        r.raise_for_status()
        return r.json() or []


def is_cardio(type_key: str) -> bool:
    extra = {t.strip().lower() for t in env().get("FITNESS_EXTRA_CARDIO", "").split(",") if t.strip()}
    k = (type_key or "").lower()
    return k in extra or any(h in k for h in CARDIO_HINTS)


def intense_minutes(a, min_zone):
    """Minutes at jogging effort or harder: time in HR zone >= min_zone. Activities
    recorded without heart rate fall back to Garmin's moderate + vigorous minutes."""
    zones = [a.get(f"hrTimeInZone_{i}") for i in range(1, 6)]
    if any(z is not None for z in zones):
        return sum((z or 0) for z in zones[min_zone - 1:]) / 60
    return float((a.get("moderateIntensityMinutes") or 0) + (a.get("vigorousIntensityMinutes") or 0))


def summarize(activities):
    """-> {date: {"cardio_min" (zone >= FITNESS_MIN_ZONE), "total_min", "intensity_min",
    "activities": [...]}}"""
    min_zone = max(1, min(5, int(env().get("FITNESS_MIN_ZONE") or 3)))
    count_all = (env().get("FITNESS_COUNT") or "all").lower() != "intense"
    days = {}
    for a in activities:
        day = (a.get("startTimeLocal") or "")[:10]
        if not day:
            continue
        kind = (a.get("activityType") or {}).get("typeKey", "unknown")
        mins = (a.get("duration") or 0) / 60
        d = days.setdefault(day, {"cardio_min": 0.0, "total_min": 0.0, "intensity_min": 0, "activities": []})
        d["total_min"] += mins
        hard = intense_minutes(a, min_zone)
        d["cardio_min"] += mins if count_all else hard
        # Garmin's own intensity minutes: vigorous count double toward the 150/week goal
        d["intensity_min"] += (a.get("moderateIntensityMinutes") or 0) + 2 * (a.get("vigorousIntensityMinutes") or 0)
        d["activities"].append({"start": a.get("startTimeLocal"), "type": kind, "minutes": round(mins, 1),
                                "high_intensity_min": round(hard, 1), "avg_hr": a.get("averageHR"),
                                "name": a.get("activityName")})
    for d in days.values():
        d["cardio_min"], d["total_min"] = round(d["cardio_min"], 1), round(d["total_min"], 1)
    return days


def load_history():
    try:
        with open(HISTORY_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_history(days):
    hist = load_history()
    hist.update(days)
    tmp = HISTORY_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(dict(sorted(hist.items())), fh, indent=1)
    os.replace(tmp, HISTORY_PATH)


# ---------------------------------------------------------------- Habitica
def _habitica(method, path, **kw):
    e = env()
    uid, key = e.get("HABITICA_USER_ID"), e.get("HABITICA_API_TOKEN")
    if not uid or not key:
        raise RuntimeError("HABITICA_USER_ID / HABITICA_API_TOKEN missing in .env")
    r = requests.request(method, HABITICA + path, timeout=20, headers={
        "x-api-user": uid, "x-api-key": key, "x-client": f"{uid}-UBCMCP", "Content-Type": "application/json"}, **kw)
    body = r.json() if r.content else {}
    if not r.ok or not body.get("success", True):
        raise RuntimeError(f"Habitica {r.status_code}: {body.get('message') or r.text[:200]}")
    return body.get("data")


def cardio_task(goal):
    """The Habitica daily to check off; created once (every day) if it doesn't exist."""
    tid = env().get("HABITICA_CARDIO_TASK_ID")
    if tid:
        try:
            return _habitica("GET", f"/tasks/{tid}")
        except RuntimeError:
            log(f"saved cardio task {tid} not found; recreating")
    for t in _habitica("GET", "/tasks/user", params={"type": "dailys"}):
        if re.fullmatch(r"\d+ min cardio", t["text"].strip().lower()):
            set_key(ENV_PATH, "HABITICA_CARDIO_TASK_ID", t["id"], quote_mode="always")
            return t
    t = _habitica("POST", "/tasks/user", json={
        "type": "daily", "text": f"{goal:.0f} min cardio", "priority": 1.5, "frequency": "daily", "everyX": 1,
        "notes": f"Checked off automatically when Garmin logs {goal:.0f}+ activity minutes today."})
    set_key(ENV_PATH, "HABITICA_CARDIO_TASK_ID", t["id"], quote_mode="always")
    log(f"created Habitica daily '{t['text']}' ({t['id']})")
    return t


# ---------------------------------------------------------------- sync
def sync_once(garmin=None):
    """One pass: pull Garmin, update history, update/score the Habitica daily.
    Returns a short status dict."""
    garmin = garmin or Garmin()
    goal = float(env().get("FITNESS_CARDIO_GOAL_MIN") or 30)
    today = dt.date.today()
    days = summarize(garmin.activities(today - dt.timedelta(days=7), today))
    save_history(days)
    t = days.get(today.isoformat(), {"cardio_min": 0.0})
    minutes = t["cardio_min"]

    task = cardio_task(goal)
    title = f"{goal:.0f} min cardio"
    if task.get("text") != title:  # keep the daily's name in step with the goal
        _habitica("PUT", f"/tasks/{task['id']}", json={"text": title})
        task["text"] = title
    what = ("activity minutes today (walks count)" if (env().get("FITNESS_COUNT") or "all").lower() != "intense"
            else "min at jogging effort or harder today (HR zone 3+)")
    note = f"Garmin: {minutes:.0f}/{goal:.0f} {what}; auto-checks at {goal:.0f}."
    if task.get("notes") != note:
        _habitica("PUT", f"/tasks/{task['id']}", json={"notes": note})
    scored = False
    if minutes >= goal and task.get("isDue", True) and not task.get("completed"):
        _habitica("POST", f"/tasks/{task['id']}/score/up")
        scored = True
        log(f"cardio goal reached ({minutes:.0f} min) - checked off '{task['text']}' in Habitica")
    return {"date": today.isoformat(), "cardio_min": minutes, "goal": goal,
            "done": scored or bool(task.get("completed")), "checked_off_now": scored}


def main():
    if "--once" in sys.argv:
        print(json.dumps(sync_once(), indent=1))
        return
    garmin = Garmin()
    log("fitness sync started (every %d min)" % (POLL_SECONDS // 60))
    last = None
    while True:
        try:
            s = sync_once(garmin)
            line = f"{s['cardio_min']:.0f}/{s['goal']:.0f} min cardio today, {'done' if s['done'] else 'not yet'}"
            if line != last:
                log(line)
                last = line
        except Exception as exc:  # network, expired key, Habitica down: retry next round
            log(f"sync failed: {type(exc).__name__}: {exc}")
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
