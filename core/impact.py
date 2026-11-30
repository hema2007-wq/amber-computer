"""Delay calculation (PRD 8.5). Plain code: finish-to-start links, calendar days."""

from datetime import date, timedelta
from decimal import Decimal
from graphlib import CycleError, TopologicalSorter


def _day(value: str) -> date:
    return date.fromisoformat(value)


def compute(
    activities: dict, arrivals: dict, daily_cost: dict | None = None,
    cost_source: str | None = None,
) -> dict:
    """activities: id -> {planned_start, duration_days, after, requires, required_by?}
    arrivals: item -> {date, source}
    """
    unknown = sorted(
        f"{i} links to unknown activity {p}"
        for i, a in activities.items() for p in a.get("after", []) if p not in activities
    )
    try:
        order = list(TopologicalSorter(
            {i: [p for p in a.get("after", []) if p in activities]
             for i, a in activities.items()}
        ).static_order())
    except CycleError:
        return {"status": "cannot_determine", "problems": ["The schedule has a cycle"],
                "activities": [], "days_late": None, "cost": None}

    finish: dict[str, date] = {}
    causes: dict[str, list[str]] = {}  # every record that decided each finish date
    affected, late, problems = [], [], list(unknown)
    for key in order:
        activity = activities[key]
        if "duration_days" not in activity or "planned_start" not in activity:
            problems.append(f"{key} lacks a start or duration")
            continue
        planned = _day(activity["planned_start"])
        duration = timedelta(days=activity["duration_days"])
        predecessors = activity.get("after", [])
        if any(p not in finish for p in predecessors):
            problems.append(f"{key} depends on an activity that cannot be calculated")
            continue
        starts = [planned] + [finish[p] for p in predecessors]
        arriving = []
        for item in activity.get("requires", []):
            if item not in arrivals:
                problems.append(f"No arrival date for {item}, needed by {key}")
                continue
            arriving.append(arrivals[item])
            starts.append(_day(arrivals[item]["date"]))
        start = max(starts)
        sources = [f"activity/{key}"]
        for previous in predecessors:
            # Only what actually set the start date, plus the link itself.
            sources += causes[previous] if finish[previous] == start else [f"activity/{previous}"]
        sources += [a["source"] for a in arriving]
        sources = list(dict.fromkeys(sources))
        causes[key] = sources
        finish[key] = start + duration
        shift = (finish[key] - (planned + duration)).days
        if shift > 0:
            affected.append({"activity": key, "new_start": start.isoformat(),
                             "new_finish": finish[key].isoformat(), "shift_days": shift,
                             "sources": sources})
        if "required_by" in activity:
            days = max(0, (finish[key] - _day(activity["required_by"])).days)
            cited = sources + ([cost_source] if cost_source and days else [])
            late.append({"milestone": key, "days_late": days, "sources": cited,
                         "required_by": activity["required_by"],
                         "forecast": finish[key].isoformat()})

    days_late = max((m["days_late"] for m in late), default=0)
    cost = None
    if daily_cost is not None:
        cost = {"amount": str(Decimal(daily_cost["amount"]) * days_late),
                "currency": daily_cost["currency"]}
    return {
        "status": "cannot_determine" if problems else "ok",
        "problems": problems, "activities": affected, "milestones": late,
        "days_late": None if problems else days_late,
        "cost": None if problems else cost,
        "cost_note": None if cost else "unknown: no daily delay cost in the data",
    }
