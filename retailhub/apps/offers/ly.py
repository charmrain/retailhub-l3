"""Find last year's offer for a store's week (system design 4.3).

Matching is on VillageID + brand, never LeaseID alone, so a renewed lease or a
moved store still finds its history. Sources, first hit wins: offers processed in
Retail Hub, then imported weekly history, then imported campaigns (their own dates,
any that overlap last year's week), then imported monthly history.
"""

from dataclasses import dataclass, field
from datetime import date

from django.conf import settings

from apps.offers.models import LyOffer, Offer, OfferComparison
from apps.stores.brands import base_brand_key
from apps.stores.models import Store
from apps.stores.weeks import ly_week_start, week_end

Source = OfferComparison.Source


@dataclass
class LyMatch:
    source: str
    week_start: date
    text: str = ""
    mechanics: list = field(default_factory=list)
    ref_id: str = ""
    # Set instead of text when several last-year offers disagree and a person has to choose.
    candidates: list = field(default_factory=list)


def resolve_ly(submission):
    ly_week = ly_week_start(submission.week_start)
    store = Store.objects.filter(lease_id=submission.lease_id).first()
    if store is None:
        return LyMatch(Source.NONE, ly_week)
    key = store.brand_key
    if store.is_popup and settings.POPUP_COMPARE_WITH_MAIN_STORE:
        key = base_brand_key(store.brand_name)
    finders = (
        (Source.OFFER, _retail_hub_offers), (Source.LY_WEEK, _history_weeks),
        (Source.LY_RANGE, _history_ranges), (Source.LY_MONTH, _history_months),
    )
    for source, finder in finders:
        if candidates := finder(store.village_id, key, ly_week):
            return _pick(source, ly_week, candidates, submission.lease_id)
    return LyMatch(Source.NONE, ly_week)


def _retail_hub_offers(village_id, key, ly_week):
    leases = list(Store.objects.filter(village_id=village_id, brand_key=key).values_list("lease_id", flat=True))
    # The copy that counted last year (Offer.master_en): Retail's saved copy, else the AI's (no confirm from v0.43).
    offers = Offer.objects.filter(
        review_status__in=[Offer.ReviewStatus.CONFIRMED, Offer.ReviewStatus.PENDING_REVIEW],
        submission__week_start=ly_week, submission__lease_id__in=leases,
    ).select_related("submission")
    return [
        {"lease_id": o.submission.lease_id, "text": o.master_en, "mechanics": o.mechanics, "ref_id": f"offer:{o.pk}"}
        for o in offers.order_by("pk") if o.master_en
    ]


def _history(queryset):
    return [
        {"lease_id": h.lease_id, "text": h.text, "mechanics": h.mechanics, "ref_id": f"ly_offer:{h.pk}"}
        for h in queryset.order_by("pk")
    ]


def _history_weeks(village_id, key, ly_week):
    """Weekly records of any week in last year's period (a two-week period holds two)."""
    return _history(
        LyOffer.objects.filter(
            village_id=village_id, brand_key=key, period_type=LyOffer.PeriodType.WEEK,
            period_start__range=(ly_week, week_end(ly_week)),
        )
    )


def _history_ranges(village_id, key, ly_week):
    """Campaigns with their own dates (about two weeks) that overlap last year's period, even by a day."""
    return _history(
        LyOffer.objects.filter(
            village_id=village_id, brand_key=key, period_type=LyOffer.PeriodType.RANGE,
            period_start__lte=week_end(ly_week), period_end__gte=ly_week,
        )
    )


def _history_months(village_id, key, ly_week):
    return _history(
        LyOffer.objects.filter(
            village_id=village_id, brand_key=key, period_type=LyOffer.PeriodType.MONTH,
            period_start__lte=ly_week, period_end__gte=ly_week,
        )
    )


def _normalized(text):
    return " ".join(text.lower().split())


def _pick(source, ly_week, candidates, lease_id):
    same_lease = [candidate for candidate in candidates if candidate["lease_id"] == lease_id]
    if same_lease:
        chosen = same_lease[0]
    elif len({_normalized(candidate["text"]) for candidate in candidates}) == 1:
        chosen = candidates[0]
    else:
        return LyMatch(source, ly_week, candidates=candidates)
    return LyMatch(source, ly_week, text=chosen["text"], mechanics=chosen["mechanics"], ref_id=chosen["ref_id"])
