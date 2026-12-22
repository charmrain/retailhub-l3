"""Collection periods, shared by Offer sync, YoY comparison and reporting.

Brand Service collects offers every two weeks, so a period is OFFER_PERIOD_WEEKS ISO weeks (Monday to
Sunday), counted from OFFER_PERIOD_ANCHOR, a Monday that starts a period: with the defaults, 2026-11-02
starts W45–W46 (11/02–11/15), then W47–W48, and so on, both ways in time. In the code a "week" is this
period: `week_start` is the period's first Monday, the key every table stores and queries by, and
`week_end` its last Sunday.

Store and query by the Monday date, never by the week number: 2026 has 53 ISO weeks, so matching
"week N" with "week N" would be one week off for all of 2027.
"""

from datetime import date, timedelta

from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext

# Internal YoY convention: last year's same period is this period minus 52 weeks. 52 weeks is a whole
# number of periods (settings checks it), so last year's period is one of last year's periods too.
LY_OFFSET = timedelta(weeks=52)


def period_length() -> timedelta:
    return timedelta(weeks=settings.OFFER_PERIOD_WEEKS)


def week_start(day: date) -> date:
    """First Monday of the period that contains `day`."""
    monday = day - timedelta(days=day.weekday())
    weeks_in = ((monday - settings.OFFER_PERIOD_ANCHOR).days // 7) % settings.OFFER_PERIOD_WEEKS
    return monday - timedelta(weeks=weeks_in)


def week_end(day: date) -> date:
    """Last Sunday of the period that contains `day`."""
    return week_start(day) + period_length() - timedelta(days=1)


def ly_week_start(day: date) -> date:
    """First Monday of last year's same period."""
    return week_start(day) - LY_OFFSET


def week_label(day: date) -> str:
    """ISO year-weeks for display and file names, e.g. "2026-W45-W46" (one week: "2026-W45")."""
    start = week_start(day)
    year, week, _ = start.isocalendar()
    label = f"{year}-W{week:02d}"
    if settings.OFFER_PERIOD_WEEKS == 1:
        return label
    last_year, last_week, _ = (start + period_length() - timedelta(weeks=1)).isocalendar()
    return f"{label}-W{last_week:02d}" if last_year == year else f"{label}-{last_year}-W{last_week:02d}"


def period_name(day: date) -> str:
    """The period as Retail reads it (Cassandra's v11 design): "Week 45-46 (11/2-11/15)", in the page's language."""
    start = week_start(day)
    end = start + period_length() - timedelta(days=1)
    dates = {"start": f"{start.month}/{start.day}", "end": f"{end.month}/{end.day}"}
    first, last = start.isocalendar()[1], (end - timedelta(days=6)).isocalendar()[1]
    if first == last:
        return gettext("Week %(first)s (%(start)s-%(end)s)") % {"first": first, **dates}
    return gettext("Week %(first)s-%(last)s (%(start)s-%(end)s)") % {"first": first, "last": last, **dates}


def parse_week(value, today=None):
    """First Monday of the period containing the "YYYY-MM-DD" in `value`; the current period if it is missing or invalid."""
    try:
        return week_start(date.fromisoformat(value or ""))
    except ValueError:
        return week_start(today or timezone.localdate())
