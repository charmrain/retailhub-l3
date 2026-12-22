from datetime import date, timedelta

import pytest

from apps.offers.ly import resolve_ly
from apps.offers.models import LyOffer, Offer, OfferComparison, OfferSubmission
from apps.offers.tests.helpers import at
from apps.stores.brands import brand_key, is_popup
from apps.stores.models import Store

pytestmark = pytest.mark.django_db
Source = OfferComparison.Source
THIS_WEEK = date(2026, 11, 2)
LY_WEEK = date(2025, 11, 3)


def make_store(lease_id, brand_name="Golden Goose", village_id="SH1", **extra):
    return Store.objects.create(
        lease_id=lease_id, village_id=village_id, lease_type="Retail", brand_name=brand_name,
        brand_key=brand_key(brand_name), is_popup=is_popup(brand_name), synced_at=at(1), **extra,
    )


def make_submission(lease_id="GGOOH3", week_start=THIS_WEEK, text="Selected items 30% off"):
    return OfferSubmission.objects.create(
        source_id=f"{lease_id}-{week_start}", lease_id=lease_id, week_start=week_start, offer_text=text,
        status="active", source_version=1, updated_at=at(2), content_hash="h", synced_at=at(2),
    )


def make_confirmed(lease_id, week_start, text):
    return Offer.objects.create(
        submission=make_submission(lease_id, week_start, text),
        review_status=Offer.ReviewStatus.CONFIRMED, final_text_en=text,
    )


def make_history(text, period_type=LyOffer.PeriodType.WEEK, start=LY_WEEK, end=None, brand_name="Golden Goose", lease_id=""):
    return LyOffer.objects.create(
        village_id="SH1", brand_name=brand_name, brand_key=brand_key(brand_name), lease_id=lease_id,
        period_type=period_type, period_start=start, period_end=end or start + timedelta(days=6), offer_text=text,
    )


@pytest.fixture(autouse=True)
def golden_goose():
    make_store("GGOOH3")


def test_confirmed_offer_from_last_year_comes_first():
    make_confirmed("GGOOH3", LY_WEEK, "Selected items 20% off")
    make_history("From the history file")

    match = resolve_ly(make_submission())

    assert (match.source, match.text, match.week_start) == (Source.OFFER, "Selected items 20% off", LY_WEEK)


def test_weekly_history_is_next():
    make_history("Selected items 20% off")

    match = resolve_ly(make_submission())

    assert (match.source, match.text) == (Source.LY_WEEK, "Selected items 20% off")
    assert match.ref_id.startswith("ly_offer:")


# Last year's period is 2025-11-03 to 11-16 (two weeks).
@pytest.mark.parametrize("start, end, found", [
    (date(2025, 11, 6), date(2025, 11, 15), True),  # Ski Season, inside it
    (date(2025, 10, 27), date(2025, 11, 3), True),  # ends on its first Monday
    (date(2025, 11, 16), date(2025, 11, 29), True),  # starts on its last Sunday
    (date(2025, 10, 20), date(2025, 11, 2), False),  # ends the Sunday before
    (date(2025, 11, 17), date(2025, 11, 30), False),  # starts the Monday after
])
def test_a_campaign_matches_every_period_it_overlaps(start, end, found):
    make_history("Ski Season offer", LyOffer.PeriodType.RANGE, start, end)

    match = resolve_ly(make_submission())

    assert (match.source, match.text) == ((Source.LY_RANGE, "Ski Season offer") if found else (Source.NONE, ""))


def test_weekly_history_comes_before_campaigns_and_campaigns_before_months():
    submission = make_submission()
    make_history("November", LyOffer.PeriodType.MONTH, date(2025, 11, 1), date(2025, 11, 30))
    make_history("Ski Season", LyOffer.PeriodType.RANGE, date(2025, 11, 6), date(2025, 11, 15))
    assert resolve_ly(submission).source == Source.LY_RANGE

    make_history("Week 45")
    assert resolve_ly(submission).source == Source.LY_WEEK


def test_monthly_history_matches_the_month_of_last_years_week():
    make_history("October offer", LyOffer.PeriodType.MONTH, date(2025, 10, 1), date(2025, 10, 31))
    make_history("November offer", LyOffer.PeriodType.MONTH, date(2025, 11, 1), date(2025, 11, 30))

    match = resolve_ly(make_submission())

    assert (match.source, match.text) == (Source.LY_MONTH, "November offer")


def test_nothing_found_last_year():
    match = resolve_ly(make_submission())
    assert (match.source, match.text) == (Source.NONE, "")


def test_unknown_store_has_no_last_year():
    make_history("Selected items 20% off")
    assert resolve_ly(make_submission(lease_id="NEWXH1")).source == Source.NONE


def test_brand_match_survives_a_lease_change():
    make_store("GGOOH1", is_deleted=True)  # last year's lease, since renewed as GGOOH3
    make_confirmed("GGOOH1", LY_WEEK, "Selected items 20% off")

    assert resolve_ly(make_submission()).text == "Selected items 20% off"


def test_same_lease_wins_among_several_stores():
    make_store("GGOOH9")  # a second Golden Goose store in the same village
    make_history("Other store offer", lease_id="GGOOH9")
    make_history("Our offer", lease_id="GGOOH3")

    assert resolve_ly(make_submission()).text == "Our offer"


def test_disagreeing_offers_need_a_person():
    make_history("Selected items 20% off")
    make_history("Selected items 30% off")

    match = resolve_ly(make_submission())

    assert match.text == ""
    assert [candidate["text"] for candidate in match.candidates] == ["Selected items 20% off", "Selected items 30% off"]


def test_same_text_in_another_case_is_not_a_conflict():
    make_history("Selected items 20% off")
    make_history("selected  items 20% OFF")

    match = resolve_ly(make_submission())

    assert (match.text, match.candidates) == ("Selected items 20% off", [])


def test_popup_matches_the_main_store_only_when_switched_on(settings):
    make_store("GGOOH13", brand_name="Golden Goose Pop-up")
    make_history("Main store offer")
    submission = make_submission(lease_id="GGOOH13")

    assert resolve_ly(submission).source == Source.NONE
    settings.POPUP_COMPARE_WITH_MAIN_STORE = True
    assert resolve_ly(submission).text == "Main store offer"


def test_period_after_a_53_week_year():
    make_history("Early January offer", start=date(2026, 1, 5))  # the second week of last year's period

    match = resolve_ly(make_submission(week_start=date(2026, 12, 28)))  # 2026-W53 and 2027-W01

    assert (match.week_start, match.text) == (date(2025, 12, 29), "Early January offer")


def test_weekly_history_of_either_week_of_last_years_period():
    make_history("Second week offer", start=date(2025, 11, 10))

    assert resolve_ly(make_submission()).text == "Second week offer"
