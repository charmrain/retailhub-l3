from datetime import date

import pytest
from django.core.management import call_command

from apps.ai.client import AIError
from apps.ai.tests.test_rules import COACH_LY, COACH_TY
from apps.offers import comparison
from apps.offers.comparison import compare_due
from apps.offers.models import LyOffer, Offer, OfferComparison
from apps.offers.processing import process_due
from apps.offers.sync import run_incremental
from apps.offers.tests.helpers import FakeClient, at, remote
from apps.stores.models import Store

pytestmark = pytest.mark.django_db
TODAY = date(2026, 11, 4)


def last_year(text, mechanics):
    return LyOffer.objects.create(
        village_id="SH1", brand_name="Golden Goose", brand_key="GOLDEN GOOSE", period_type=LyOffer.PeriodType.WEEK,
        period_start=date(2025, 11, 3), period_end=date(2025, 11, 9), offer_text=text, mechanics=mechanics,
    )


@pytest.fixture(autouse=True)
def coach_like_offer():
    Store.objects.create(
        lease_id="GGOOH3", village_id="SH1", lease_type="Retail",
        brand_name="Golden Goose", brand_key="GOLDEN GOOSE", synced_at=at(1),
    )
    last_year("Up to 50% off + extra 10% off 2 pcs", COACH_LY)
    run_incremental(FakeClient([remote(offer_text="Up to 50% off + extra 20% off 2 pcs")]))
    process_due()
    Offer.objects.update(mechanics=COACH_TY)  # what a real model extracts; the offline stub extracts nothing


def no_ai(monkeypatch):
    monkeypatch.setattr(comparison, "compare_offers", lambda *args, **kwargs: pytest.fail("AI must not be called"))


def current():
    return OfferComparison.objects.get(is_current=True)


def test_rule_decides_against_last_years_week():
    summary = compare_due(today=TODAY)

    result = current()
    assert summary.compared == 1
    assert (result.result, result.method, result.ly_source) == ("stronger", "rule", "ly_offer_week")
    assert (result.ly_text, result.ly_week_start) == ("Up to 50% off + extra 10% off 2 pcs", date(2025, 11, 3))


def test_comparison_is_reused_until_something_changes():
    compare_due(today=TODAY)

    summary = compare_due(today=TODAY)

    assert (summary.compared, summary.reused) == (0, 1)
    assert OfferComparison.objects.count() == 1


def test_edited_text_gets_a_new_comparison_and_keeps_history():
    compare_due(today=TODAY)
    Offer.objects.update(
        review_status=Offer.ReviewStatus.CONFIRMED, final_text_en="Up to 50% off; buy 2 items and enjoy an extra 20% off."
    )

    summary = compare_due(today=TODAY)

    assert summary.compared == 1
    assert OfferComparison.objects.count() == 2
    assert OfferComparison.objects.filter(is_current=True).count() == 1


def test_no_last_year_offer_needs_no_ai(monkeypatch):
    no_ai(monkeypatch)
    LyOffer.objects.all().delete()

    compare_due(today=TODAY)

    assert (current().result, current().method) == ("no_ly", "none")


def test_conflicting_last_year_offers_need_a_person(monkeypatch):
    no_ai(monkeypatch)
    last_year("Selected items 40% off", [])

    compare_due(today=TODAY)

    assert current().result == "needs_review"
    assert len(current().candidates) == 2


def test_ai_failure_is_counted_and_retried_next_run(monkeypatch):
    def fail(*args, **kwargs):
        raise AIError("timeout")

    monkeypatch.setattr(comparison, "compare_offers", fail)

    summary = compare_due(today=TODAY)

    assert summary.failed == 1
    assert not OfferComparison.objects.exists()


def test_old_weeks_are_settled():
    assert compare_due(today=date(2027, 1, 4)).compared == 0


def test_process_offers_also_compares(monkeypatch, capsys):
    monkeypatch.setattr(comparison.timezone, "localdate", lambda: TODAY)

    call_command("process_offers")

    assert "同比：新判定 1" in capsys.readouterr().out
