"""Keep each offer's current YoY comparison up to date (system design 4.3, 7.3).

A comparison is recomputed only when its input changes: this year's text or
mechanics, or what was found for last year. Earlier comparisons are kept.
"""

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.ai.client import AIError
from apps.ai.compare import compare_offers
from apps.offers.ly import resolve_ly
from apps.offers.models import Offer, OfferComparison
from apps.stores.weeks import week_start

logger = logging.getLogger(__name__)

# Offers from this many weeks back are re-checked on every run; older weeks are settled.
RECHECK_WEEKS = 5
COMPARED_STATUSES = (Offer.ReviewStatus.PENDING_REVIEW, Offer.ReviewStatus.CONFIRMED)


@dataclass
class CompareSummary:
    compared: int = 0
    reused: int = 0
    failed: int = 0

    def text(self):
        return f"新判定 {self.compared}，沿用 {self.reused}，失败 {self.failed}"


def compare_due(today=None, limit=None):
    """Refresh the comparisons of recent weeks. `limit` caps the new judgements made in one run."""
    cutoff = week_start(today or timezone.localdate()) - timedelta(weeks=RECHECK_WEEKS)
    summary = CompareSummary()
    offers = Offer.objects.filter(review_status__in=COMPARED_STATUSES, submission__week_start__gte=cutoff)
    for offer in offers.select_related("submission").order_by("pk"):
        if limit and summary.compared >= limit:
            break
        try:
            changed = refresh_comparison(offer)
        except AIError as exc:
            logger.warning("YoY comparison failed for offer %s: %s", offer.pk, exc)
            summary.failed += 1
            continue
        if changed:
            summary.compared += 1
        else:
            summary.reused += 1
    return summary


def refresh_comparison(offer):
    """True if a new comparison was made, False if the current one still holds. Raises AIError."""
    match = resolve_ly(offer.submission)
    text = offer.final_text_en or offer.std_text_en
    payload = [text, offer.mechanics, match.source, match.text, match.mechanics, match.candidates]
    input_hash = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    current = offer.comparisons.filter(is_current=True).first()
    if current and current.input_hash == input_hash:
        return False

    fields = {
        "ly_source": match.source,
        "ly_ref_id": match.ref_id,
        "ly_week_start": match.week_start,
        "ly_text": match.text,
        "candidates": match.candidates,
        "input_hash": input_hash,
    }
    if match.source == OfferComparison.Source.NONE:
        fields.update(
            result=OfferComparison.Result.NO_LY, method=OfferComparison.Method.NONE, reason="去年同期没有找到这个品牌的 Offer"
        )
    elif match.candidates:
        fields.update(
            result=OfferComparison.Result.NEEDS_REVIEW,
            method=OfferComparison.Method.NONE,
            reason=f"去年同期有 {len(match.candidates)} 条不同的 Offer，需要人工确认用哪一条",
        )
    else:
        decision = compare_offers(text, offer.mechanics, match.text, match.mechanics, object_ref=f"offer:{offer.pk}")
        fields.update(
            result=decision.result, reason=decision.reason, method=decision.method,
            ai_model=decision.model, prompt_version=decision.prompt_version,
        )

    with transaction.atomic():
        offer.comparisons.filter(is_current=True).update(is_current=False)
        OfferComparison.objects.create(offer=offer, **fields)
    return True
