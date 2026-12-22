from datetime import date

import pytest
from django.db import IntegrityError

from apps.offers.models import Offer, OfferComparison, OfferSubmission
from apps.offers.tests.helpers import at

pytestmark = pytest.mark.django_db


def make_submission(**overrides):
    values = {
        "source_id": "OF1",
        "lease_id": "GGOOH3",
        "week_start": date(2026, 11, 2),
        "offer_text": "Selected items 30% off",
        "status": OfferSubmission.Status.ACTIVE,
        "source_version": 1,
        "updated_at": at(2),
        "content_hash": "x",
        "synced_at": at(2),
    }
    values.update(overrides)
    return OfferSubmission.objects.create(**values)


def test_independent_source_ids_same_store_and_period_are_preserved():
    first = make_submission()
    second = make_submission(source_id="OF2")
    assert first.period_id == second.period_id
    assert OfferSubmission.objects.count() == 2
    with pytest.raises(IntegrityError):
        make_submission(source_id="OF2")


def test_content_hash_depends_on_text_and_status():
    base = OfferSubmission.compute_hash("Selected items 30% off", "active")
    assert base == OfferSubmission.compute_hash("Selected items 30% off", "active")
    assert base != OfferSubmission.compute_hash("Selected items 30% off", "withdrawn")
    assert base != OfferSubmission.compute_hash("Selected items 40% off", "active")


def test_only_one_current_comparison_per_offer():
    offer = Offer.objects.create(submission=make_submission())
    values = {"ly_source": "none", "ly_week_start": date(2025, 11, 3), "result": "no_ly", "method": "none", "input_hash": "h"}
    OfferComparison.objects.create(offer=offer, **values)
    with pytest.raises(IntegrityError):
        OfferComparison.objects.create(offer=offer, **values)


def test_historical_comparisons_do_not_consume_current_unique_key():
    offer = Offer.objects.create(submission=make_submission())
    values = {"ly_source": "none", "ly_week_start": date(2025, 11, 3), "result": "no_ly", "method": "none", "input_hash": "h"}
    old = OfferComparison.objects.create(offer=offer, is_current=False, **values)
    OfferComparison.objects.create(offer=offer, is_current=False, **values)
    current = OfferComparison.objects.create(offer=offer, **values)
    old.refresh_from_db()
    current.refresh_from_db()
    assert old.current_offer_key is None
    assert current.current_offer_key == offer.pk
    OfferComparison.objects.filter(pk=current.pk).update(is_current=False)
    replacement = OfferComparison.objects.create(offer=offer, **values)
    replacement.refresh_from_db()
    assert replacement.current_offer_key == offer.pk
    assert offer.comparisons.filter(is_current=True).count() == 1
