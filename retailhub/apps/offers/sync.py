"""Legacy business/fixture adapter into OfferSubmission (system design 6.4).

Production v1.1 commands and admin actions use shop_offer_sync instead; its
checkpoint and native records are deliberately separate from this legacy path.

Brand Service keeps one record per store and week and bumps `version` on every
edit. Retail Hub mirrors that: insert new records, overwrite on a newer version,
and keep each distinct content in OfferSubmissionVersion.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.offers.brand_service import BrandServiceClient
from apps.offers.models import OfferSubmission, OfferSubmissionVersion, SyncRun
from apps.stores.models import Store
from apps.stores.weeks import period_length, week_start

logger = logging.getLogger(__name__)

# Fetch a little before the last watermark, so records saved around the cut-off are never missed.
OVERLAP = timedelta(minutes=5)
COUNTERS = ("fetched", "inserted", "updated", "unchanged", "ignored")


def last_watermark():
    return (
        SyncRun.objects.filter(source=SyncRun.Source.LEGACY, kind=SyncRun.Kind.INCREMENTAL, status=SyncRun.Status.SUCCESS)
        .exclude(watermark_to=None)
        .order_by("-started_at")
        .values_list("watermark_to", flat=True)
        .first()
    )


def run_incremental(client=None):
    """Fetch everything changed since the last successful run and apply it."""
    now = timezone.now()
    since = last_watermark()
    query_since = since - OVERLAP if since else None
    run = SyncRun.objects.create(kind=SyncRun.Kind.INCREMENTAL, started_at=now, watermark_from=query_since)
    try:
        result = (client or configured_client()).fetch(updated_since=query_since)
        with transaction.atomic():
            apply_offers(result.offers, run, now)
        run.errors.extend(result.errors)
        latest = max((offer.updated_at for offer in result.offers), default=None)
        run.watermark_to = since if result.errors else max((moment for moment in (latest, since) if moment), default=None)
        run.status = SyncRun.Status.SUCCESS
    except Exception as exc:
        _fail(run, exc)
    finally:
        run.finished_at = timezone.now()
        run.save()
    return run


def run_reconcile(client=None, today=None):
    """Re-read this period and the one before in full: fill anything missed, report records only we have."""
    now = timezone.now()
    this_week = week_start(today or timezone.localdate())
    weeks = [this_week, this_week - period_length()]
    run = SyncRun.objects.create(kind=SyncRun.Kind.RECONCILE, started_at=now)
    try:
        client = client or configured_client()
        results = {None: client.fetch()} if getattr(client, "native_dates", False) else {week: client.fetch(week_start=week) for week in weeks}
        with transaction.atomic():
            for week, result in results.items():
                apply_offers(result.offers, run, now)
                run.errors.extend(result.errors)
                remote_ids = {offer.id for offer in result.offers}
                local_only = (
                    OfferSubmission.objects.filter(**({"week_start": week} if week else {}))
                    .exclude(source_id__in=remote_ids)
                    .values_list("source_id", flat=True)
                )
                run.errors.extend(f"本地有、接口没有的记录：{source_id}（{week}）" for source_id in local_only)
        run.status = SyncRun.Status.SUCCESS
    except Exception as exc:
        _fail(run, exc)
    finally:
        run.finished_at = timezone.now()
        run.save()
    return run


def _fail(run, exc):
    logger.exception("Offer sync failed")
    for name in COUNTERS:  # the transaction was rolled back, so nothing was applied
        setattr(run, name, 0)
    run.status = SyncRun.Status.FAILED
    run.errors.append(str(exc))


def apply_offers(offers, run, now):
    """Write fetched records and count the outcome on `run`. Call inside a transaction."""
    lease_ids = {offer.lease_id for offer in offers}
    known = set(Store.objects.filter(lease_id__in=lease_ids).values_list("lease_id", flat=True))
    run.unknown_leases = sorted(set(run.unknown_leases) | (lease_ids - known))
    for offer in offers:
        run.fetched += 1
        _apply_one(offer, run, now)


def _apply_one(remote, run, now):
    content_hash = OfferSubmission.compute_hash(remote.offer_text, remote.status)
    submissions = OfferSubmission.objects.select_for_update()
    by_id = submissions.filter(source_id=remote.id).first()
    by_week = None if remote.end_date else submissions.filter(lease_id=remote.lease_id, week_start=remote.week_start).first()

    submission = by_id or by_week
    if submission is None:
        submission = OfferSubmission.objects.create(
            source_id=remote.id,
            lease_id=remote.lease_id,
            week_start=remote.week_start,
            valid_until=remote.end_date,
            period=_remote_period(remote),
            content_hash=content_hash,
            synced_at=now,
            **_fields(remote),
        )
        _add_version(submission, remote, now)
        run.inserted += 1
        return

    if by_id and by_week and by_id.pk != by_week.pk:
        run.errors.append(
            f"记录 {remote.id} 改到了 {remote.lease_id} {remote.week_start}，"
            f"但那一期已有记录 {by_week.source_id}，未处理"
        )
        return
    if by_id is None:
        # Brand Service should never create a second record for the same store and week.
        run.errors.append(
            f"{remote.lease_id} {remote.week_start} 出现两个记录 ID"
            f"（{submission.source_id}、{remote.id}），以最后修改的为准"
        )
        if remote.updated_at <= submission.updated_at:
            run.ignored += 1
            return
    elif remote.version is not None and remote.version <= submission.source_version:
        run.ignored += 1
        return
    elif remote.version is None:
        if remote.updated_at < submission.updated_at or (remote.updated_at == submission.updated_at and content_hash == submission.content_hash
                and (submission.week_start, submission.valid_until) == (remote.week_start, remote.end_date) and remote.metadata == submission.source_metadata):
            run.ignored += 1
            return

    content_changed = (bool(remote.end_date) and (submission.week_start, submission.valid_until) != (remote.week_start, remote.end_date)) or content_hash != submission.content_hash or (submission.lease_id, submission.week_start) != (
        remote.lease_id,
        remote.week_start,
    )
    submission.source_id = remote.id
    submission.lease_id = remote.lease_id
    previous_start = submission.week_start
    submission.week_start = remote.week_start
    if not remote.end_date and previous_start != remote.week_start:
        # Legacy records can explicitly move to another period. Do not retain the old end date.
        from apps.offers.models import OfferPeriod
        known = OfferPeriod.objects.filter(kind="collection", start_date=remote.week_start)
        period = known.get() if known.count() == 1 else OfferPeriod.for_dates(
            remote.week_start, remote.week_start + period_length() - timedelta(days=1))
        submission.period, submission.valid_until = period, period.end_date
    if remote.end_date:
        submission.valid_until = remote.end_date
        submission.period = _remote_period(remote)
    local_revision = submission.source_version + 1 if remote.version is None else remote.version
    for name, value in _fields(remote, local_revision).items():
        setattr(submission, name, value)
    submission.content_hash = content_hash
    submission.synced_at = now
    submission.save()
    if content_changed:
        _add_version(submission, remote, now)
        run.updated += 1
    else:
        run.unchanged += 1


def _fields(remote, local_revision=None):
    return {
        "offer_text": remote.offer_text,
        "status": remote.status,
        "source_version": local_revision if local_revision is not None else (remote.version or 1),
        "source_metadata": remote.metadata,
        "submitted_by": remote.submitted_by,
        "submitted_at": remote.submitted_at,
        "updated_by": remote.updated_by,
        "updated_at": remote.updated_at,
    }


def _add_version(submission, remote, now):
    OfferSubmissionVersion.objects.get_or_create(
        submission=submission,
        source_version=submission.source_version,
        defaults={
            "valid_from": submission.week_start, "valid_until": submission.valid_until,
            "source_metadata": remote.metadata,
            "offer_text": remote.offer_text,
            "status": remote.status,
            "updated_by": remote.updated_by,
            "updated_at": remote.updated_at,
            "synced_at": now,
        },
    )


def _remote_period(remote):
    from apps.offers.models import OfferPeriod
    if not remote.end_date:
        return None
    return OfferPeriod.for_dates(remote.week_start, remote.end_date, name=remote.period_name,
        key=f"upstream:{remote.period_key}" if remote.period_key else "")


class NativeSyncClient:
    native_dates = True

    def __init__(self, client=None):
        from apps.offers.shop_offer_api import ShopOfferClient
        self.client = client or ShopOfferClient()

    def fetch(self, *, updated_since=None, week_start=None):
        from apps.offers.brand_service import FetchResult, RemoteOffer
        result = self.client.fetch(updated_since=updated_since)
        return FetchResult(offers=[RemoteOffer(id=r.id, lease_id=r.lease_id, week_start=r.start_date,
            end_date=r.end_date, status="active", offer_text=r.content, version=None,
            submitted_by="", submitted_at=r.created_at, updated_by="", updated_at=r.updated_at,
            metadata=r.raw) for r in result.offers], errors=result.errors)


def configured_client():
    if settings.BRAND_SERVICE_APP_KEY or settings.BRAND_SERVICE_SIGN_KEY:
        return NativeSyncClient()
    return BrandServiceClient()
