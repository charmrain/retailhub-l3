"""AI backlog metrics and targeted operator reprocessing for existing Offers."""

from dataclasses import dataclass

from django.db import transaction

from apps.ai.tracing import collect_gaps
from apps.audit.events import record_event
from apps.audit.models import AuditLog
from apps.offers.comparison import compare_due
from apps.offers.models import Offer
from apps.offers.processing import due_offers, process_one

# One click handles at most this many offers, so the page answers well before the request times out
# (each AI call may take up to AI_TIMEOUT_SECONDS). The scheduled process_offers picks up the rest.
MANUAL_BATCH = 20

@dataclass
class Outcome:
    level: str  # "success", "warning" or "error", as in django.contrib.messages
    text: str


def due_count():
    """Offers waiting for AI processing, including failed ones that will still be retried."""
    return due_offers().count()


def reprocess(offers):
    """Send the selected offers that are waiting or failed through AI again, failed ones from a fresh count.

    Offers already processed are left alone: reprocessing clears Retail's review. Returns
    (outcome, skipped), where skipped is the number of offers left alone.
    """
    retry = [offer for offer in offers if offer.review_status in (Offer.ReviewStatus.PENDING_PROCESS, Offer.ReviewStatus.AI_FAILED)]
    skipped = len(offers) - len(retry)
    if not retry:
        return None, skipped
    retry = retry[:MANUAL_BATCH]
    with transaction.atomic():  # no audit record, no change
        record_event(
            AuditLog.Category.ADMIN, "offer_reprocess", object_type="offer",
            detail={"offer_ids": [offer.pk for offer in retry]},
        )
        for offer in retry:
            offer.review_status, offer.retry_count = Offer.ReviewStatus.PENDING_PROCESS, 0
            offer.save(update_fields=["review_status", "retry_count"])
    with collect_gaps() as gaps:
        results = [process_one(offer.pk, trigger="manual_retry") for offer in retry]
    comparisons = compare_due(limit=MANUAL_BATCH)
    failed = results.count("failed")
    text = (
        f"重新处理 {len(retry)} 条：成功 {results.count('processed')}，无需处理 {results.count('no_offer')}，"
        f"失败 {failed}；同比：{comparisons.text()}"
    )
    if gaps:
        text += f"；{len(gaps)} 条追溯不完整，请查 trace_gap 日志"
    return Outcome("warning" if failed or gaps else "success", text), skipped
