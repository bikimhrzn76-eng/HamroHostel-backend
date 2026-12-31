"""What is being served: the weekly schedule, with any change made for one particular date on top."""
from datetime import datetime, time, timedelta

from django.utils import timezone

from .models import MEALS, Menu, WeeklyMeal

# Only used to work out which meal comes next when the hostel has not set a time.
FALLBACK_TIMES = {"breakfast": time(7, 30), "lunch": time(12, 0), "snacks": time(16, 0), "dinner": time(19, 0)}


def weekday_of(day):
    """0 is Sunday, matching the Nepali week."""
    return (day.weekday() + 1) % 7


def menus(org_id, start, days=1):
    """[{date, weekday, meals: [...]}] for `days` days from `start`."""
    weekly = {(w.weekday, w.meal): w for w in WeeklyMeal.objects.filter(organization_id=org_id)}
    changes = {(m.date, m.meal): m for m in Menu.objects.filter(organization_id=org_id, date__gte=start, date__lt=start + timedelta(days=days))}
    result = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        meals = []
        for meal in MEALS:
            w, c = weekly.get((weekday_of(day), meal)), changes.get((day, meal))
            served = (c and c.time) or (w and w.time)
            name = (c and c.name) or (w.name if w else "")
            description = (c and c.items) or (w.description if w else "")
            meals.append({
                "meal": meal, "name": name, "description": description,
                "time": served.strftime("%H:%M") if served else "",
                "cancelled": bool(c and c.cancelled), "note": c.note if c else "",
                "changed": bool(c and (c.name or c.items or c.time or c.cancelled)),
                "planned": bool(name or description),
            })
        result.append({"date": day, "weekday": weekday_of(day), "meals": meals})
    return result


def next_meal(org_id):
    """The next planned, not cancelled meal today or tomorrow. A meal counts as current for an hour after it starts."""
    now = timezone.localtime()
    for day in menus(org_id, now.date(), 2):
        upcoming = []
        for m in day["meals"]:
            at = time.fromisoformat(m["time"]) if m["time"] else FALLBACK_TIMES[m["meal"]]
            starts = timezone.make_aware(datetime.combine(day["date"], at))
            if m["planned"] and not m["cancelled"] and starts + timedelta(hours=1) > now:
                upcoming.append((starts, m))
        if upcoming:
            return {**min(upcoming, key=lambda x: x[0])[1], "date": day["date"]}
    return None
