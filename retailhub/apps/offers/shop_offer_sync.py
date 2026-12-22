"""v1.1 source ingestion: shared checkpoint minus five minutes, atomic data + checkpoint.

Native records and business Offer rows are committed together; AI processing remains separate.
"""
import hashlib
import json
import logging
from contextlib import nullcontext

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.offers.models import ShopOffer, ShopOfferRevision, ShopOfferSyncState, SyncRun
from apps.offers.shop_offer_api import ShopOfferClient, parse_shanghai_time
from apps.offers.shop_offer_master import project
from apps.offers.sync import OVERLAP
from apps.stores.models import Store

logger = logging.getLogger(__name__)
STATE_KEY = "shop_offer_v1"


def last_watermark():
    return ShopOfferSyncState.objects.filter(pk=STATE_KEY).values_list("watermark", flat=True).first()


def run_incremental(client=None, *, trigger=SyncRun.Trigger.COMMAND, user=None, initial_since=None):
    return _run(client, trigger=trigger, user=user, initial_since=initial_since, kind=SyncRun.Kind.INCREMENTAL)


def run_reconcile(client=None, *, trigger=SyncRun.Trigger.COMMAND, user=None, initial_since=None):
    """Compatibility entry: repeat the safe increment, not an unsupported full-period query."""
    return _run(client, trigger=trigger, user=user, initial_since=initial_since, kind=SyncRun.Kind.REPLAY)


def _initial_time(value):
    value = value if value is not None else settings.BRAND_SERVICE_SYNC_START_TIME
    if not value:
        raise ValueError(
            "尚未初始化：请明确设置 BRAND_SERVICE_SYNC_START_TIME（上海时间 yyyy-MM-dd HH:mm:ss），"
            "或执行 sync_offers --initial-since 指定起点；不会默认全量拉取。"
        )
    if isinstance(value, str):
        return parse_shanghai_time(value)
    if timezone.is_naive(value):
        raise ValueError("初始化起点 datetime 必须带时区")
    return value


def sync_pipeline(run, initial_since):
    """Run the source + Master transaction, returning only this run's source IDs for AI."""
    source_ids = set()
    _run(None, trigger=run.trigger, user=None, initial_since=initial_since, kind=run.kind,
         run=run, source_ids=source_ids)
    return source_ids


def _run(client, *, trigger, user, initial_since, kind, run=None, source_ids=None):
    run = run or SyncRun.objects.create(
        source=SyncRun.Source.SHOP_OFFER, kind=kind, trigger=trigger,
        triggered_by=user, started_at=timezone.now(),
    )
    try:
        # A DB row lock (not a RUNNING flag) serializes manual/cron runs, including
        # the fetch. A crash releases the lock; it cannot leave a permanent gate.
        with transaction.atomic():
            ShopOfferSyncState.objects.get_or_create(pk=STATE_KEY)
            state = ShopOfferSyncState.objects.select_for_update().get(pk=STATE_KEY)
            if state.watermark is not None:
                query_since = state.watermark - OVERLAP
            else:
                query_since = state.initial_since or _initial_time(initial_since)
            run.watermark_from = query_since
            api_context = nullcontext(client) if client is not None else ShopOfferClient()
            with api_context as api:
                result = api.fetch(updated_since=query_since)
            run.fetched = len(result.offers) + len(result.errors)
            if result.errors:
                run.errors.extend(result.errors)
                raise ValueError("接口存在记录解析异常，本轮未落库，水位不推进")
            if any(offer.updated_at < query_since for offer in result.offers):
                raise ValueError("接口返回了 updateTime 早于查询起点的记录，本轮未落库，水位不推进")
            if run.pipeline_steps:
                run.pipeline_steps["fetch"] = {"status": "success", "fetched": run.fetched}
                run.pipeline_steps["master"] = {"status": "running"}
            if source_ids is not None:
                source_ids.update(offer.id for offer in result.offers)
            now = timezone.now()
            lease_ids = {offer.lease_id for offer in result.offers}
            known = set(Store.objects.filter(lease_id__in=lease_ids).values_list("lease_id", flat=True))
            run.unknown_leases = sorted(lease_ids - known)
            master_counts = dict.fromkeys(("inserted", "updated", "unchanged", "ignored"), 0)
            for offer in result.offers:
                outcome = _apply_one(offer, run, now, project_master=state.master_initialized)
                if outcome:
                    master_counts[outcome] += 1
            if not state.master_initialized:
                # One-time catch-up for records already mirrored before Master integration.
                for source in ShopOffer.objects.order_by("source_id").iterator():
                    master_counts[project(source, now)] += 1
                    if source_ids is not None:
                        source_ids.add(source.source_id)
                state.master_initialized = True
            latest = max((offer.updated_at for offer in result.offers), default=None)
            if latest is not None:
                state.watermark = max(state.watermark, latest) if state.watermark else latest
            if state.initial_since is None:
                state.initial_since = query_since
            state.save()
            run.watermark_to = state.watermark
            if run.pipeline_steps:
                run.pipeline_steps["master"] = {"status": "success", **master_counts}
                # Keep the whole run open while AI works. The checkpoint is already safely committed.
            else:
                run.status = SyncRun.Status.SUCCESS
                run.finished_at = timezone.now()
            # If the run receipt cannot be saved, source records and checkpoint
            # roll back too. Never commit data but lose its successful receipt.
            run.save()
    except Exception as exc:
        logger.exception("Brand Service source sync failed (run %s)", run.pk)
        for name in ("inserted", "updated", "unchanged", "ignored"):
            setattr(run, name, 0)
        run.watermark_to = None
        run.status = SyncRun.Status.FAILED
        run.errors.append(str(exc))
        if run.pipeline_steps:
            if run.pipeline_steps["fetch"]["status"] == "success":
                run.pipeline_steps["master"] = {"status": "failed"}
            else:
                run.pipeline_steps["fetch"] = {"status": "failed", "fetched": run.fetched}
                run.pipeline_steps["master"] = {"status": "skipped"}
            run.pipeline_steps["ai"] = {"status": "skipped"}
        run.finished_at = timezone.now()
        run.save()
    return run


def _payload_hash(raw):
    # Timestamp-only edits do not generate duplicate business snapshots. Actual
    # content, date, village, lease and metadata changes do generate a revision.
    business = {key: value for key, value in raw.items() if key not in {"createTime", "updateTime"}}
    encoded = json.dumps(business, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _apply_one(remote, run, now, *, project_master):
    existing = ShopOffer.objects.filter(pk=remote.id).first()
    if existing and remote.updated_at < existing.source_updated_at:
        run.ignored += 1
        return "ignored" if project_master else None
    digest = _payload_hash(remote.raw)
    changed = existing is None or existing.payload_hash != digest
    if existing and not changed and existing.raw_payload == remote.raw:
        run.unchanged += 1
        return "unchanged" if project_master else None
    revision = existing.revision + int(changed) if existing else 1
    values = {
        "lease_id": remote.lease_id, "village_id": remote.village_id,
        "period_type": remote.period_type, "start_date": remote.start_date, "end_date": remote.end_date,
        "content": remote.content, "source_created_at": remote.created_at, "source_updated_at": remote.updated_at,
        "raw_payload": remote.raw, "payload_hash": digest, "revision": revision, "synced_at": now,
    }
    if existing is None:
        existing = ShopOffer.objects.create(source_id=remote.id, **values)
        run.inserted += 1
    else:
        for key, value in values.items():
            setattr(existing, key, value)
        existing.save()
        if changed:
            run.updated += 1
        else:
            run.unchanged += 1
    if changed:
        ShopOfferRevision.objects.create(
            offer=existing, revision=revision, raw_payload=remote.raw,
            source_updated_at=remote.updated_at, observed_at=now,
        )
    if project_master:
        return project(existing, now) if changed else "unchanged"
