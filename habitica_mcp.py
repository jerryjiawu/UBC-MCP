"""MCP server for Habitica (habits, dailies, to-dos, rewards).

Configure in .env:

    HABITICA_USER_ID=...     (Habitica -> Settings -> Site Data / API -> User ID)
    HABITICA_API_TOKEN=...   (same page -> API Token)

.env is re-read on every call, so changes apply without restarting the client.
"""
import os

import requests
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(PROJECT_ROOT, ".env")
API = "https://habitica.com/api/v3"
APP_NAME = "UBCMCP"

mcp = FastMCP("habitica-mcp")


def _headers():
    load_dotenv(ENV_PATH, override=True)
    uid = os.getenv("HABITICA_USER_ID", "").strip()
    key = os.getenv("HABITICA_API_TOKEN", "").strip()
    if not uid or not key:
        raise RuntimeError("Habitica is not configured. Set HABITICA_USER_ID and HABITICA_API_TOKEN in .env.")
    return {"x-api-user": uid, "x-api-key": key, "x-client": f"{uid}-{APP_NAME}",
            "Content-Type": "application/json"}


def _call(method, path, **kw):
    r = requests.request(method, API + path, headers=_headers(), timeout=20, **kw)
    body = r.json() if r.content else {}
    if not r.ok or not body.get("success", True):
        raise RuntimeError(f"Habitica {r.status_code}: {body.get('message') or r.text[:200]}")
    return body.get("data")


def _brief(t):
    out = {"id": t["id"], "type": t["type"], "text": t["text"]}
    for k in ("notes", "completed", "isDue", "streak", "date", "priority", "value"):
        if t.get(k) not in (None, "", []):
            out[k] = t[k]
    if t.get("checklist"):
        out["checklist"] = [{"id": c["id"], "text": c["text"], "completed": c["completed"]} for c in t["checklist"]]
    return out


@mcp.tool()
def get_stats() -> dict:
    """Your character: level, HP, XP, mana, gold, class."""
    u = _call("GET", "/user", params={"userFields": "stats,profile"})
    s = u["stats"]
    lvl = s.get("lvl", 1)
    # maxHealth / toNextLevel / maxMP aren't always stored; fall back to Habitica's formulas
    max_hp = s.get("maxHealth", 50)
    to_next = s.get("toNextLevel") or round((0.25 * lvl ** 2 + 10 * lvl + 139.75) / 10) * 10
    max_mp = s.get("maxMP") or (30 + 2 * s.get("int", 0) + lvl * 2)
    return {"name": u.get("profile", {}).get("name"), "level": lvl, "class": s.get("class"),
            "hp": f'{s.get("hp", 0):.0f}/{max_hp}', "xp": f'{s.get("exp", 0):.0f}/{to_next}',
            "mp": f'{s.get("mp", 0):.0f}/{max_mp}', "gold": round(s.get("gp", 0), 1)}


@mcp.tool()
def list_tasks(task_type: str = "") -> list:
    """List tasks. task_type: habits | dailys | todos | rewards | completedTodos, or empty for all active."""
    params = {"type": task_type} if task_type else {}
    return [_brief(t) for t in _call("GET", "/tasks/user", params=params)]


@mcp.tool()
def create_task(text: str, task_type: str = "todo", notes: str = "", priority: float = 1,
                due_date: str = "", checklist: list[str] | None = None) -> dict:
    """Create a task. task_type: habit | daily | todo | reward.
    priority (difficulty): 0.1 trivial, 1 easy, 1.5 medium, 2 hard.
    due_date: YYYY-MM-DD (to-dos only). checklist: list of item texts."""
    body = {"text": text, "type": task_type, "notes": notes, "priority": priority}
    if due_date:
        body["date"] = due_date
    if checklist:
        body["checklist"] = [{"text": c} for c in checklist]
    return _brief(_call("POST", "/tasks/user", json=body))


@mcp.tool()
def score_task(task_id: str, direction: str = "up") -> dict:
    """Check off / score a task. direction 'up' (done / +habit) or 'down' (-habit / undo)."""
    d = _call("POST", f"/tasks/{task_id}/score/{direction}")
    return {k: d.get(k) for k in ("delta", "hp", "exp", "gp", "mp", "lvl")}


@mcp.tool()
def update_task(task_id: str, text: str = "", notes: str = "", due_date: str = "", priority: float = 0,
                cost: float = 0, habit_buttons: str = "", weekdays: str = "") -> dict:
    """Edit a task. Empty/zero fields are left unchanged.
    due_date: YYYY-MM-DD (to-dos). priority: 0.1/1/1.5/2. cost: gold price (rewards).
    habit_buttons: 'up', 'down' or 'both' (habits).
    weekdays: days a daily is due, e.g. 'mon,tue,wed,thu,fri' or 'all'."""
    body = {k: v for k, v in {"text": text, "notes": notes, "date": due_date, "priority": priority}.items() if v}
    if cost:
        body["value"] = cost
    if habit_buttons:
        body["up"] = habit_buttons in ("up", "both")
        body["down"] = habit_buttons in ("down", "both")
    if weekdays:
        days = {"mon": "m", "tue": "t", "wed": "w", "thu": "th", "fri": "f", "sat": "s", "sun": "su"}
        want = set(days) if weekdays.strip() == "all" else {d.strip()[:3].lower() for d in weekdays.split(",")}
        body["frequency"] = "weekly"
        body["repeat"] = {v: (k in want) for k, v in days.items()}
    return _brief(_call("PUT", f"/tasks/{task_id}", json=body))


@mcp.tool()
def score_checklist_item(task_id: str, item_id: str) -> dict:
    """Toggle one checklist item on a task."""
    return _brief(_call("POST", f"/tasks/{task_id}/checklist/{item_id}/score"))


@mcp.tool()
def delete_task(task_id: str) -> str:
    """Delete a task permanently."""
    _call("DELETE", f"/tasks/{task_id}")
    return "deleted"


@mcp.tool()
def run_cron() -> str:
    """Start a new Habitica day now (applies missed-daily damage, resets dailies)."""
    _call("POST", "/cron")
    return "cron run"


if __name__ == "__main__":
    mcp.run()
