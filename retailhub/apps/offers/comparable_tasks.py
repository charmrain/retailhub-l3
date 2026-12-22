"""Persist progress, reuse completed inputs, and never hold a web request through a whole AI batch."""
import logging
from django.db import transaction
from apps.audit.events import record_event
from apps.audit.models import AuditLog
from apps.offers import comparable, periods
from apps.offers.models import ComparableRun, Offer
from apps.pop import tasks
from apps.stores.models import Store
from apps.accounts.access import allowed_villages

log = logging.getLogger(__name__)


def start(user, group, rows, query, selection=None):
    ids = [r.offer.pk for r in rows if r.offer and r.offer.review_status in ("confirmed", "pending_review") and r.submission.status == "active"]
    with transaction.atomic():
        run = ComparableRun.objects.create(user=user, period=group, offer_ids=ids,
            picks={str(pk): query.get(f"pick_{pk}", "") for pk in ids}, context={**query.dict(),
                "current_scope": {"start": str(selection.start), "end": str(selection.end), "period": selection.period.pk if selection.period else None} if selection else {}})
        record_event(AuditLog.Category.CHANGE, "comparable_start", user=user, object_type="comparable_run", object_id=run.pk,
            detail={"period": group.pk, "offer_ids": ids, "context": query.dict()})
    tasks.start(work, run.pk)
    return run


def work(run_id):
    run = ComparableRun.objects.select_related("user", "period").get(pk=run_id)
    try:
        with tasks.heartbeat(ComparableRun, run.pk):
            periods.group_or_404(run.user, str(run.period_id))
            allowed = allowed_villages(run.user)
            for pk in run.offer_ids:
                offer = Offer.objects.select_related("submission").filter(pk=pk).first()
                if not offer:
                    run.errors.append(f"Offer {pk}: 记录已不存在")
                elif allowed is not None and not Store.objects.filter(lease_id=offer.submission.lease_id, village_id__in=allowed).exists():
                    run.errors.append(f"Offer {pk}: 无权访问该店铺")
                elif offer.review_status not in ("confirmed", "pending_review") or offer.submission.status != "active":
                    run.errors.append(f"Offer {pk}: 当前无可比较文案")
                else:
                    try:
                        # Evaluate before the short result+audit transaction (no AI-duration DB transaction).
                        comparable.refresh(offer, run.period, run.picks.get(str(pk), ""), actor=run.user, run_id=run.pk)
                    except Exception as exc:
                        log.exception("Comparable run %s offer %s failed", run.pk, pk)
                        run.errors.append(f"Offer {pk}: {exc}")
                run.done += 1
                tasks.report(ComparableRun, run.pk, done=run.done, errors=run.errors)
            tasks.finish(run, "failed" if run.errors else "done", "; ".join(run.errors))
    except Exception as exc:
        log.exception("Comparable run %s failed", run.pk)
        tasks.finish(run, "failed", str(exc))
