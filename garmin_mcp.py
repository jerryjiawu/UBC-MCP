"""MCP server: your exercise from Garmin Connect (Personal API), plus the
Garmin -> Habitica cardio sync. Shares fitness.py with the background sync.

Needs GARMIN_PERSONAL_API_KEY in .env.
"""
import datetime as dt

from mcp.server.fastmcp import FastMCP

import fitness

mcp = FastMCP("garmin-mcp")
_garmin = fitness.Garmin()


@mcp.tool()
def exercise_summary(days: int = 7) -> dict:
    """Exercise per day for the last `days` days (max 90): high-intensity minutes
    ("cardio_min" = jogging effort or harder, i.e. heart-rate zone 3+), total activity
    minutes, Garmin intensity minutes (vigorous count double), and the activities.
    Also how many days met the daily goal."""
    days = max(1, min(int(days), 90))
    today = dt.date.today()
    per_day = fitness.summarize(_garmin.activities(today - dt.timedelta(days=days - 1), today, limit=200))
    fitness.save_history(per_day)
    goal = float(fitness.env().get("FITNESS_CARDIO_GOAL_MIN") or 30)
    out, hit = [], 0
    for i in range(days):
        d = (today - dt.timedelta(days=i)).isoformat()
        rec = per_day.get(d, {"cardio_min": 0, "total_min": 0, "intensity_min": 0, "activities": []})
        hit += rec["cardio_min"] >= goal
        out.append({"date": d, **rec})
    return {"goal_min_per_day": goal, "days_goal_met": f"{hit}/{days}",
            "cardio_min_total": round(sum(r["cardio_min"] for r in out), 1),
            "intensity_min_total": sum(r["intensity_min"] for r in out), "days": out}


@mcp.tool()
def recent_activities(limit: int = 10) -> list:
    """Your most recent Garmin activities (any date): type, start, minutes, avg HR."""
    today = dt.date.today()
    acts = _garmin.activities(today - dt.timedelta(days=365), today, limit=max(1, min(int(limit), 50)))
    return [{"start": a.get("startTimeLocal"), "type": (a.get("activityType") or {}).get("typeKey"),
             "name": a.get("activityName"), "minutes": round((a.get("duration") or 0) / 60, 1),
             "avg_hr": a.get("averageHR"),
             "high_intensity_min": round(fitness.intense_minutes(a, int(fitness.env().get("FITNESS_MIN_ZONE") or 3)), 1)}
            for a in acts]


@mcp.tool()
def sync_cardio_to_habitica() -> dict:
    """Run the Garmin -> Habitica cardio check now (normally every 15 min in the
    background): checks off the '30 min cardio' daily once today's minutes at
    jogging effort or harder (HR zone 3+) reach the goal."""
    return fitness.sync_once(_garmin)


if __name__ == "__main__":
    mcp.run()
