from datetime import date, timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.stores import dwh
from apps.stores.calendar import calendar_labels
from apps.stores.models import BusinessCalendarWeek

pytestmark = pytest.mark.django_db


def week(start, year, number):
    return [{"calendar_date": (start + timedelta(days=i)).isoformat(), "WeekYear": str(year),
             "WeekNum": str(number)} for i in range(7)]


def test_dry_run_and_incremental_year_sync(monkeypatch):
    cross_year = date(2026, 12, 28)
    first, last = date(2025, 12, 29), date(2027, 1, 3)
    old = BusinessCalendarWeek.objects.create(monday=date(2025, 12, 22), week_year=2025, week_number=52)
    rows = week(cross_year, 2027, 1)

    def fetch(start, end):
        assert (start, end) == (first, last)
        return rows

    monkeypatch.setattr(dwh, "fetch_calendar_days", fetch)
    out = StringIO()
    call_command("sync_business_calendar", "--from-year", "2026", "--to-year", "2026",
                 "--dry-run", stdout=out, stderr=StringIO())
    assert "DRY RUN" in out.getvalue() and BusinessCalendarWeek.objects.count() == 1
    for _ in range(2):
        call_command("sync_business_calendar", from_year=2026, to_year=2026, stdout=StringIO(), stderr=StringIO())
    assert calendar_labels() == {old.pk.isoformat(): "25 W52", cross_year.isoformat(): "27 W01"}
    rows[:] = week(cross_year, 2027, 2)
    call_command("sync_business_calendar", from_year=2026, to_year=2026, stdout=StringIO(), stderr=StringIO())
    assert calendar_labels()[cross_year.isoformat()] == "27 W02"


def test_incomplete_and_conflicting_rows_do_not_overwrite_prior_weeks(monkeypatch):
    jan4, jan11, jan18 = date(2027, 1, 4), date(2027, 1, 11), date(2027, 1, 18)
    BusinessCalendarWeek.objects.create(monday=jan4, week_year=2027, week_number=2)
    rows = week(jan4, 2027, 4)[:-1] + week(jan11, 2027, 3) + week(jan18, 2027, 4)
    rows.append({**week(jan18, 2027, 4)[0], "WeekNum": "5"})
    monkeypatch.setattr(dwh, "fetch_calendar_days", lambda *_: rows)
    out = StringIO()
    call_command("sync_business_calendar", from_year=2027, to_year=2027, stderr=out)
    assert calendar_labels() == {"2027-01-04": "27 W02", "2027-01-11": "27 W03"}
    assert "未覆盖" in out.getvalue()


@pytest.mark.parametrize("failure", [[], dwh.DwhError("DWH offline")])
def test_no_valid_source_keeps_previous_local_snapshot(monkeypatch, failure):
    BusinessCalendarWeek.objects.create(monday=date(2027, 1, 4), week_year=2027, week_number=2)

    def fetch(*_):
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(dwh, "fetch_calendar_days", fetch)
    with pytest.raises(CommandError, match="未写入"):
        call_command("sync_business_calendar", from_year=2027, to_year=2027)
    assert calendar_labels() == {"2027-01-04": "27 W02"}
