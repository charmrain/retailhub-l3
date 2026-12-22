"""Collection periods: two weeks from OFFER_PERIOD_ANCHOR (2026-11-02), Brand Service's cycle."""

from datetime import date

import pytest

from apps.stores.weeks import ly_week_start, parse_week, period_length, week_end, week_label, week_start


@pytest.mark.parametrize(
    "day, expected_start, expected_end",
    [
        (date(2026, 11, 2), date(2026, 11, 2), date(2026, 11, 15)),  # Monday that starts a period
        (date(2026, 11, 9), date(2026, 11, 2), date(2026, 11, 15)),  # its second Monday
        (date(2026, 11, 15), date(2026, 11, 2), date(2026, 11, 15)),  # its last Sunday
        (date(2026, 11, 16), date(2026, 11, 16), date(2026, 11, 29)),  # the next period
        (date(2026, 11, 1), date(2026, 10, 19), date(2026, 11, 1)),  # before the anchor too
        (date(2027, 1, 1), date(2026, 12, 28), date(2027, 1, 10)),  # a period across the new year
    ],
)
def test_period_bounds(day, expected_start, expected_end):
    assert (week_start(day), week_end(day)) == (expected_start, expected_end)
    assert period_length().days == 14


# 52 weeks back is 26 periods, so last year's same period is one of last year's periods.
@pytest.mark.parametrize(
    "day, expected_label, expected_ly_start, expected_ly_label",
    [
        (date(2026, 11, 2), "2026-W45-W46", date(2025, 11, 3), "2025-W45-W46"),
        (date(2026, 11, 20), "2026-W47-W48", date(2025, 11, 17), "2025-W47-W48"),
        (date(2026, 12, 28), "2026-W53-2027-W01", date(2025, 12, 29), "2026-W01-W02"),
        # 2026 has 53 ISO weeks, so in 2027 periods start on even ISO weeks; the dates stay 14 days apart.
        (date(2027, 11, 8), "2027-W44-W45", date(2026, 11, 2), "2026-W45-W46"),
    ],
)
def test_last_year_same_period(day, expected_label, expected_ly_start, expected_ly_label):
    assert week_label(day) == expected_label
    assert ly_week_start(day) == expected_ly_start
    assert week_label(ly_week_start(day)) == expected_ly_label
    assert week_start(ly_week_start(day)) == ly_week_start(day)


def test_parse_week_from_a_query_parameter():
    assert parse_week("2026-11-12") == date(2026, 11, 2)
    assert parse_week("not a date", today=date(2026, 11, 12)) == date(2026, 11, 2)
    assert parse_week(None, today=date(2026, 11, 16)) == date(2026, 11, 16)


def test_one_week_periods_still_work(settings):
    settings.OFFER_PERIOD_WEEKS = 1

    assert (week_start(date(2026, 11, 12)), week_end(date(2026, 11, 12))) == (date(2026, 11, 9), date(2026, 11, 15))
    assert (week_label(date(2026, 11, 2)), ly_week_start(date(2026, 11, 9))) == ("2026-W45", date(2025, 11, 10))
