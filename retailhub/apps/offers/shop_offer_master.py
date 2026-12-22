"""Project Brand Service records by source ID without overwriting signed-off copy."""
from apps.offers.models import Offer, OfferPeriod, OfferSubmission, OfferSubmissionVersion


def project(source, now):
    """Called inside the sync transaction. Lock Offer first, as AI and Retail edits do."""
    submission = OfferSubmission.objects.filter(source_id=source.source_id).first()
    offer = None
    if submission is not None:
        offer = Offer.objects.select_for_update().filter(submission_id=submission.pk).first()
        # The preceding read was not locked. Read again after serializing with Retail/AI.
        submission.refresh_from_db()
    else:
        submission = OfferSubmission(source_id=source.source_id, source_version=0)

    previous = {
        "text": submission.offer_text,
        "start": str(submission.week_start or ""),
        "end": str(submission.valid_until or ""),
    }
    text_changed = submission.offer_text != source.content
    date_changed = (submission.week_start, submission.valid_until) != (source.start_date, source.end_date)
    # Returning rows are visible Offers, not evidence of withdrawal or a separate no-offer status.
    active = OfferSubmission.Status.ACTIVE
    changed = (not submission.pk or text_changed or date_changed or submission.lease_id != source.lease_id
               or submission.status != active or _business_metadata(submission.source_metadata) != _business_metadata(source.raw_payload))
    if not changed and submission.updated_at == source.source_updated_at and submission.source_metadata == source.raw_payload:
        if offer is None and Offer.objects.get_or_create(submission=submission)[1]:
            return "inserted"
        return "unchanged"
    outcome = "updated" if changed else "unchanged"
    if not submission.pk or date_changed:
        submission.period = OfferPeriod.for_dates(source.start_date, source.end_date)
    submission.lease_id = source.lease_id
    submission.week_start, submission.valid_until = source.start_date, source.end_date
    submission.offer_text = source.content
    submission.status = active
    submission.submitted_at = source.source_created_at
    submission.updated_at = source.source_updated_at
    submission.source_metadata = source.raw_payload
    submission.content_hash = OfferSubmission.compute_hash(source.content, active)
    submission.synced_at = now
    submission.source_version += int(changed)
    submission.save()
    if changed:
        OfferSubmissionVersion.objects.create(
            submission=submission, source_version=submission.source_version,
            valid_from=source.start_date, valid_until=source.end_date, source_metadata=source.raw_payload,
            offer_text=source.content, status=active, updated_at=source.source_updated_at, synced_at=now,
        )
    if offer is None:
        if Offer.objects.get_or_create(submission=submission)[1]:
            outcome = "inserted"
    elif _is_manual(offer) and (text_changed or date_changed):
        pending = offer.upstream_review
        baseline = pending.get("before", previous)
        new_review = {
            "version": submission.source_version, "before": baseline,
            "text_changed": baseline["text"] != source.content,
            "dates_changed": (baseline["start"], baseline["end"]) != (str(source.start_date), str(source.end_date)),
        }
        if new_review["text_changed"]:
            if not text_changed and pending.get("draft_status"):
                new_review.update({key: pending[key] for key in ("draft_status", "draft", "error", "attempts") if key in pending})
            else:
                new_review["draft_status"] = "pending"
        if new_review["text_changed"] or new_review["dates_changed"]:
            offer.upstream_review = new_review
            offer.save(update_fields=["upstream_review"])
        else:
            # Source reverted to the last acknowledged input. Do not queue AI to erase the Master.
            offer.upstream_review = {}
            offer.processed_hash = submission.content_hash
            offer.save(update_fields=["upstream_review", "processed_hash"])

    return outcome


def _is_manual(offer):
    return (offer.review_status == Offer.ReviewStatus.CONFIRMED or
            (offer.review_status == Offer.ReviewStatus.NO_OFFER and offer.reviewed_at is not None))


def _business_metadata(payload):
    return {key: value for key, value in payload.items() if key not in {"createTime", "updateTime"}}
