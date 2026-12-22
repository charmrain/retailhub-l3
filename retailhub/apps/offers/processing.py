"""Offer processing state (system design 4.5): new and changed submissions go through AI
standardization and then wait for Retail's review."""

from dataclasses import dataclass

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.ai.client import AIError
from apps.ai.standardize import standardize
from apps.offers.models import Offer, OfferSubmission
from apps.ai import tracing
from apps.offers.copy_trace import source_event

MAX_ATTEMPTS = 3


@dataclass
class ProcessSummary:
    queued: int = 0
    processed: int = 0
    no_offer: int = 0
    failed: int = 0
    trace_gaps: int = 0

    def text(self):
        note = f"；{self.trace_gaps} 条追溯不完整，请查 trace_gap 日志" if self.trace_gaps else ""
        return f"新排队 {self.queued}，成功 {self.processed}，无需处理 {self.no_offer}，失败 {self.failed}{note}"


def queue_changed(*, source_ids=None):
    """Create Offer rows for new submissions; send offers whose submission changed back to processing."""
    missing = OfferSubmission.objects.filter(offer__isnull=True)
    if source_ids is not None:
        missing = missing.filter(source_id__in=source_ids)
    new = sum(Offer.objects.get_or_create(submission_id=pk)[1] for pk in missing.values_list("pk", flat=True))
    requeued = 0
    stale = (
        Offer.objects.filter(upstream_review={})
        .exclude(review_status=Offer.ReviewStatus.PENDING_PROCESS)
        .exclude(processed_hash=F("submission__content_hash"))
    )
    if source_ids is not None:
        stale = stale.filter(submission__source_id__in=source_ids)
    for offer_id in stale.values_list("pk", flat=True):
        with transaction.atomic():
            offer = stale.select_for_update(of=("self",)).select_related("submission").filter(pk=offer_id).first()
            if offer is None:
                continue  # its source review or processing state changed since the initial query
            if offer.review_status == Offer.ReviewStatus.AI_FAILED and offer.attempted_hash == offer.submission.content_hash:
                continue
            offer.review_status = Offer.ReviewStatus.PENDING_PROCESS
            offer.retry_count = 0
            offer.save(update_fields=["review_status", "retry_count"])
            requeued += 1
    return new + requeued


def due_offers():
    return Offer.objects.filter(
        (Q(review_status=Offer.ReviewStatus.PENDING_PROCESS)
         | Q(review_status=Offer.ReviewStatus.AI_FAILED, retry_count__lt=MAX_ATTEMPTS))
        & Q(upstream_review={})
        | Q(upstream_review__draft_status="pending")
    )


def process_due(limit=None):
    summary = ProcessSummary(queued=queue_changed())
    due = due_offers().order_by("id").values_list("id", flat=True)
    with tracing.collect_gaps() as gaps:
        for offer_id in list(due[:limit] if limit else due):
            outcome = process_one(offer_id, only_due=True)
            if outcome:
                setattr(summary, outcome, getattr(summary, outcome) + 1)
    summary.trace_gaps = len(gaps)
    return summary


def process_one(offer_id, *, only_due=False, trigger="queue", batch=None):
    """Process one offer. Returns "processed", "no_offer", "failed", or None if another run holds it."""
    with transaction.atomic():
        offer = (
            Offer.objects.select_for_update(skip_locked=True, of=("self",))
            .select_related("submission")
            .filter(pk=offer_id)
            .first()
        )
        if offer is None:
            return None
        if not offer.upstream_review:
            return _process_current(offer, only_due, trigger, batch)
        if offer.upstream_review.get("draft_status") != "pending":
            return None
    # The draft is not the live Master; do not hold a row lock during the AI call.
    return _process_upstream_draft(offer, trigger, batch)


def _process_current(offer, only_due, trigger, batch):
    if only_due and not (offer.review_status == Offer.ReviewStatus.PENDING_PROCESS or
                         (offer.review_status == Offer.ReviewStatus.AI_FAILED and offer.retry_count < MAX_ATTEMPTS)):
        return None  # another worker or a Retail action resolved the queued item
    submission = offer.submission
    event = source_event(offer, "current", trigger=trigger, batch=batch, retry=offer.retry_count)
    offer.copy_event_id = None
    offer.attempted_hash = submission.content_hash
    _clear_result(offer)

    if submission.status != OfferSubmission.Status.ACTIVE:
        tracing.record(event, "skipped")
        _mark_done(offer, Offer.ReviewStatus.NO_OFFER)
        return "no_offer"

    try:
        result = tracing.call(event, standardize, object_ref=f"submission:{submission.pk}")
    except AIError as exc:
        tracing.record(event, "failed")
        offer.retry_count += 1
        offer.last_error = str(exc)
        offer.review_status = Offer.ReviewStatus.AI_FAILED
        offer.save()
        return "failed"

    offer.std_text_en = result.output.standardized_en
    offer.std_text_cn = result.output.standardized_cn
    offer.mechanics = [mechanic.model_dump() for mechanic in result.output.mechanics]
    offer.tags = result.output.tags
    offer.flags = result.flags
    offer.notes = result.output.notes
    offer.promote = result.output.promote
    offer.ai_model = result.model
    offer.prompt_version = result.prompt_version
    if tracing.record(event, "applied"):
        offer.copy_event_id = event.event_id
    _mark_done(offer, Offer.ReviewStatus.PENDING_REVIEW)
    return "processed"


def _process_upstream_draft(offer, trigger, batch):
    event = source_event(offer, "draft", trigger=trigger, batch=batch, retry=offer.upstream_review.get("attempts", 0))
    review = offer.upstream_review
    submission = offer.submission
    try:
        result = tracing.call(event, standardize,
                             object_ref=f"submission:{submission.pk}:source-review:{review['version']}")
    except AIError as exc:
        attempts = review.get("attempts", 0) + 1
        changes = {"attempts": attempts, "error": str(exc), "draft_status": "failed" if attempts >= MAX_ATTEMPTS else "pending"}
        outcome = "failed"
    else:
        changes = {"draft_status": "ready", "error": "", "draft": {
            **result.output.model_dump(mode="json"), "flags": result.flags,
            "model": result.model, "prompt_version": result.prompt_version,
        }}
        outcome = "processed"
    with transaction.atomic():
        current = Offer.objects.select_for_update().filter(pk=offer.pk).first()
        if current is None or current.upstream_review != review:
            tracing.record(event, "superseded")
            return None  # a newer revision, Retail decision, or another worker won the race
        logged = tracing.record(event, "draft_ready" if outcome == "processed" else "failed")
        if logged and "draft" in changes:
            changes["draft"]["run_id"] = str(event.event_id)
        current.upstream_review = {**review, **changes}
        current.save(update_fields=["upstream_review"])
    return outcome


def _clear_result(offer):
    # New content means a new review: drop the previous AI result and confirmation.
    offer.std_text_en = offer.std_text_cn = offer.final_text_en = offer.final_text_cn = ""
    offer.mechanics, offer.tags, offer.flags, offer.notes = [], [], [], []
    offer.promote = True
    offer.reviewed_by, offer.reviewed_at = None, None


def _mark_done(offer, status):
    offer.review_status = status
    offer.processed_hash = offer.attempted_hash
    offer.processed_at = timezone.now()
    offer.retry_count = 0
    offer.last_error = ""
    offer.save()
