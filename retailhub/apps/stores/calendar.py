"""Local read model for DWH business-calendar week labels."""
from collections import defaultdict
from datetime import date, timedelta

from apps.stores.models import BusinessCalendarWeek


def calendar_labels():
    # Only one short label per week; share the same snapshot between both pickers.
    rows = BusinessCalendarWeek.objects.order_by("monday").values_list("monday", "week_year", "week_number")
    return {monday.isoformat(): f"{year % 100:02d} W{week:02d}" for monday, year, week in rows}


def complete_weeks(rows, first, last):
    """Convert the daily source into Monday buckets, never guessing a partial or conflicting week."""
    days = defaultdict(set)
    for row in rows:
        try:
            day = date.fromisoformat(row["calendar_date"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("DWH 日期维表返回了无效日期。") from exc
        if not first <= day <= last:
            raise ValueError(f"DWH 返回了范围之外的日期：{day}")
        try:
            year, week = int(row["WeekYear"]), int(row["WeekNum"])
            if not 1 <= year <= 9999 or not 1 <= week <= 53:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            days[day].add(None)
        else:
            days[day].add((year, week))

    ready, skipped = [], []
    for offset in range(0, (last - first).days + 1, 7):
        monday = first + timedelta(days=offset)
        labels = [days[monday + timedelta(days=day)] for day in range(7)]
        if None in labels[0] or len(labels[0]) != 1 or any(label != labels[0] for label in labels[1:]):
            skipped.append(monday)
            continue
        year, week = next(iter(labels[0]))
        ready.append(BusinessCalendarWeek(monday=monday, week_year=year, week_number=week))
    return ready, skipped
