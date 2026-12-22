"""Generate a period's POP deck and keep a record of it (system design 8.2, 13.1).

Generating runs in the background (apps.pop.tasks) in three stages, each reported on the job:
lay out the pages one by one, save the PPT, draw a preview picture of each page. Only the final verified candidate becomes downloadable.
When previews are explicitly unavailable, the existing export mode is marked as unverified.

The finished PPT and every download are written to the audit log; when the audit record can't
be written, the file is removed and the job fails: nothing is handed out without a record.
"""

import hashlib
import logging
import re
import shutil
import uuid
from pathlib import Path

from django.conf import settings
from django.utils.translation import gettext as _
from django.db import transaction
from django.utils import timezone

from apps.audit.events import AuditWriteError, record_event
from apps.audit.models import AuditLog
from apps.pop import library, render, tasks, delivery
from apps.pop.errors import PopError
from apps.pop.generator import Page, build_deck
from apps.pop.logos import logo_for, logo_paths, logo_scales
from apps.pop.edits import edits_for, logo_sizes, page_texts
from apps.pop.models import PopJob, PopJobItem, TaskStatus
from apps.pop.selection import week_entries
from apps.stores.scope import Scope
from apps.stores.weeks import week_label

log = logging.getLogger(__name__)
AUDIT_FAILED = "审计记录写入失败，没有生成文件，请稍后重试"
FAILED = "生成失败，请重试；一直失败请联系管理员"
DEFAULT_SECONDS_PER_PREVIEW = 1.5  # until a deck with previews has been made on this server


def file_path(job):
    return Path(settings.MEDIA_ROOT) / job.file


def village_label(job):
    return _(", ").join(job.villages) or _("All")


def rm_label(job):
    return _(", ").join(job.rms) or _("All RMs")


def download_name(job):
    dates = f"{job.week_start:%Y%m%d}-{job.period_end:%Y%m%d}_P{job.period_id}" if job.period_end else week_label(job.week_start)
    name = f"POP_{dates}_{'+'.join(job.villages) or _('all-villages')}_{'+'.join(job.rms) or _('all-RMs')}.pptx"
    return name[:-5] + "_DRAFT_NEEDS_ADJUSTMENT.pptx" if review_pages(job) else name


def error_text(error):
    """A deck's stored error in the page's language, when it is one of Retail Hub's own."""
    known = {FAILED: _("Generating failed: please try again, and tell the administrator if it keeps failing"),
             tasks.INTERRUPTED: _("Interrupted (the server restarted or something went wrong): please try again"),
             AUDIT_FAILED: _("The audit record could not be written, so no file was made. Please try again later")}
    return known.get(error, error)


def deck_villages(scope, allowed):
    """The villages a deck covers: the ticked ones; with none ticked, every village the user may see
    (() for someone who sees them all: a deck of all villages, which only such users see)."""
    if scope.villages:
        return tuple(sorted(scope.villages))
    return () if allowed is None else tuple(sorted(allowed))


def deck_scope(job):
    return Scope(job.villages, job.rms)


def visible_jobs(allowed):
    """Decks a user may see: those of villages they all may see (decks of all villages: only for users
    who see every village)."""
    if allowed is None:
        return PopJob.objects.all()
    if not allowed:
        return PopJob.objects.none()
    codes = "|".join(re.escape(village) for village in sorted(allowed))
    return PopJob.objects.filter(village_id__regex=rf"^({codes})(,({codes}))*$")


def latest_for_scope(visible, week, scope, allowed, template, period=None):
    """Prefer an exact deck; otherwise reuse the latest accessible deck covering the filters.

    The caller supplies permission-filtered jobs. Narrowing preview cards does not change a
    deck's access rules or turn its download into a filtered PPT.
    """
    villages = deck_villages(scope, allowed)
    candidates = visible.filter(period=period, week_start=week)
    if template is None:
        # Re-entering from navigation has no template id. Restore a usable deck, not
        # whichever template happens to sort first (names need not be unique).
        candidates = candidates.filter(source_template__is_active=True, file_ready_at__isnull=False)
    else:
        candidates = candidates.filter(source_template=template)
    exact = candidates.filter(village_id=",".join(villages), retail_manager=",".join(scope.rms)).first()
    if exact is not None:
        return exact

    def covers(generated, selected):
        # Empty means All, not the empty set: a narrow deck cannot cover an All request.
        return not generated or (bool(selected) and set(selected).issubset(generated))

    for job in candidates.iterator():
        if covers(job.villages, villages) and covers(job.rms, scope.rms):
            return job
    return None


def start(user, week, scope, allowed, template_slug, period=None):
    """Check there is something to print, record the job and start making it in the background.
    The deck covers deck_villages() and the ticked RMs. Raises PopError (no template, nothing to print)."""
    template = library.get(template_slug)
    scope = Scope(deck_villages(scope, allowed), scope.rms)
    entries = week_entries(week, scope, allowed, period=period)
    count = sum(1 for entry in entries if entry.included)
    if not count:
        raise PopError("这一期没有可以出 POP 的店铺")
    job = PopJob.objects.create(
        period=period, period_end=period.end_date if period else None, week_start=week, village_id=",".join(scope.villages), retail_manager=",".join(scope.rms), template=template.name,
        template_version=template.version, source_template=template, file=f"pop/{week:%Y%m%d}-{uuid.uuid4().hex[:12]}.pptx",
        slide_count=count, created_by=user, status=TaskStatus.RUNNING, stage=PopJob.Stage.LAYOUT, heartbeat_at=timezone.now(),
    )
    tasks.start(run, job.pk)
    return job


def retry(job, user, allowed):
    """The same period, villages, RMs and template again, as a new job."""
    if job.source_template is None or not job.source_template.is_active:
        raise PopError("这次用的模板已停用，请在 POP 生成页选一个模板重新生成")
    return start(user, job.week_start, deck_scope(job), allowed, job.source_template.slug, period=job.period)


def run(job_id):
    job = PopJob.objects.select_related("source_template", "created_by").get(pk=job_id)
    with tasks.heartbeat(PopJob, job.pk):
        try:
            _make_file(job)
            _make_previews(job)
        except AuditWriteError:
            job.items.all().delete()  # preserve the original all-or-nothing generation record contract
            file_path(job).unlink(missing_ok=True)
            tasks.finish(job, TaskStatus.FAILED, AUDIT_FAILED)
            return
        except PopError as exc:
            file_path(job).unlink(missing_ok=True)
            tasks.finish(job, TaskStatus.FAILED, str(exc))
            return
        except Exception:
            log.exception("POP job %s failed", job.pk)
            file_path(job).unlink(missing_ok=True)
            tasks.finish(job, TaskStatus.FAILED, FAILED)
            return
    job.stage = PopJob.Stage.DONE
    job.save(update_fields=["stage"])
    tasks.finish(job)


def _make_file(job):
    """Freeze effective input and write a provisional candidate, never a downloadable draft."""
    template = job.source_template
    if template is None:
        raise PopError("这次用的模板已不存在，请重新选择模板")
    entries = week_entries(job.week_start, deck_scope(job), period=job.period)
    included = [entry for entry in entries if entry.included]
    if not included:
        raise PopError("这一期没有可以出 POP 的店铺")
    stores = [entry.store for entry in included]
    logos, scales = logo_paths(stores), logo_scales(stores)
    sizes = logo_sizes(template, included)
    edits = edits_for(job.week_start, [store.lease_id for store in stores], period=job.period)  # Edit POP: these pages print the edit
    pages = [
        Page(*page_texts(entry, edits.get(entry.store.lease_id)), logo_for(entry.store, logos),
             logo_for(entry.store, scales) or 1.0, mechanics=entry.offer.mechanics or (),
             logo_percent=sizes.get(entry.store.lease_id, 100),
             copy_source="edit" if entry.store.lease_id in edits else "master")
        for entry in included
    ]
    records=[dict(lease_id=e.store.lease_id,brand_name=e.store.brand_name,offer_id=e.offer.pk,
                  master_cn=e.offer.master_cn,master_en=e.offer.master_en,
                  edit_id=edits[e.store.lease_id].pk if e.store.lease_id in edits else None)
             for e in included]
    state=delivery.freeze(job,template,pages,records)
    job.slide_count = len(pages)
    job.skipped = [
        {"lease_id": e.store.lease_id, "brand": e.store.brand_name, "unit": e.store.unit_no, "reason": e.reason}
        for e in entries if not e.included
    ]
    job.save(update_fields=["slide_count", "skipped"])

    results=delivery.build_attempt(job,state)
    with transaction.atomic():
        PopJobItem.objects.bulk_create(
            PopJobItem(
                job=job, page=page, offer=entry.offer, lease_id=entry.store.lease_id, brand_name=entry.store.brand_name,
                text_cn=entry.offer.master_cn, text_en=entry.offer.master_en, cn_pt=result.cn_pt,
                en_pt=result.en_pt, overflow=result.overflow, itemized=result.itemized, logo_missing=result.logo_missing,
                logo_percent=pages[page - 1].logo_percent,
                logo_width_cm=result.logo_width_cm or None, logo_height_cm=result.logo_height_cm or None,
                logo_dpi=result.logo_dpi or None, notes=result.notes, edited=entry.store.lease_id in edits,
            )
            for page, (entry, result) in enumerate(zip(included, results), start=1)
        )
        job.laid_out, job.stage = len(pages), PopJob.Stage.PREVIEWS
        job.save(update_fields=["laid_out", "stage"])


def _make_previews(job):
    """Verify finite candidates against frozen inputs, then publish one consistent winner."""
    delivery.finish(job,_audit)


def layout_manifest(job):
    """Effective printed copy/plan, deliberately not the item's Master-comparison columns."""
    return delivery.read_manifest(job)


def preview_path(job, page):
    path = job.preview_dir / f"{int(page)}.jpg"
    return path if path.is_file() else None


def review_pages(job):
    if not job.file_ready:
        return []
    return [{"page": item.page, "brand": item.brand_name,
             "label": _("Page %(page)s · %(brand)s") % {"page": item.page, "brand": item.brand_name}}
            for item in job.items.all() if item.overflow or "review" in item.notes]


def progress(job):
    """What the POP page shows while a job runs (and after): stage, counts, time left, problems."""
    stage, total = job.stage, job.slide_count or 0
    review = review_pages(job)
    if job.status == TaskStatus.RUNNING:
        if stage == PopJob.Stage.LAYOUT:
            text = _("Laying out (%(done)s/%(total)s pages)") % {"done": job.laid_out, "total": total}
        elif stage == PopJob.Stage.FILE:
            text = _("Making the PPT file")
        else:
            text = (_("Drawing previews (%(done)s/%(total)s)") % {"done": job.previews_done, "total": total} if job.previews_done
                    else _("Drawing previews (converting to PDF)"))
    elif job.status == TaskStatus.DONE:
        text = _("%(total)s pages made") % {"total": total} + (f" ({job.preview_note})" if job.preview_note else "")
    elif job.status == TaskStatus.INTERRUPTED:
        text = _("Interrupted: please try again") + (_(" (the PPT was made and can be downloaded)") if job.file_ready else "")
    else:
        text = _("Failed: %(error)s") % {"error": error_text(job.error)}
    if job.status == TaskStatus.DONE and review:
        text = _("Editable draft · %(count)s pages need adjustment (not ready to print)") % {"count": len(review)}
    return {
        "needs_review": bool(review),
        "review_pages": review,
        "review_warning": _("Adjust the listed pages in PowerPoint before printing. Full copy is retained; previews may be clipped.") if review else "",
        "download_label": _("Download editable draft PPT") if review else _("Download PPT"),
        "id": job.pk,
        "status": job.status,
        "stage": stage,
        "text": text,
        "percent": percent(job),
        "seconds_left": seconds_left(job),
        "laid_out": job.laid_out,
        "previews_done": job.previews_done,
        "total": total,
        "file_ready": job.file_ready,
        "error": job.error,
        "preview_note": job.preview_note,
    }


def percent(job):
    """Layout is the first half of the work, previews the second (when there will be previews)."""
    if job.status == TaskStatus.DONE:
        return 100
    total = job.slide_count or 1
    if job.stage == PopJob.Stage.PREVIEWS and not job.file_ready:
        return 50+round(min(job.previews_done,total)/total*45)
    if not job.file_ready:
        return round(min(job.laid_out, total) / total * (50 if render.available() else 95))
    return 50 + round(min(job.previews_done, total) / total * 50)


def seconds_left(job):
    """Time left at the pace so far (seconds per page laid out / previewed); previews not started yet
    take as long per page as on the last deck that had them. None when there is nothing to go on."""
    if job.status != TaskStatus.RUNNING:
        return None
    now, total = timezone.now(), job.slide_count or 0
    preview_pace = _last_preview_pace() if render.available() else 0.0
    if job.stage == PopJob.Stage.PREVIEWS and not job.file_ready:
        return round(preview_pace*max(0,total-job.previews_done))
    if not job.file_ready:
        if not job.laid_out:
            return None
        pace = (now - job.created_at).total_seconds() / job.laid_out
        return round(pace * (total - job.laid_out) + preview_pace * total)
    if job.previews_done:
        pace = (now - job.file_ready_at).total_seconds() / job.previews_done
        return round(pace * (total - job.previews_done))
    return round(preview_pace * total) if preview_pace else None


def _last_preview_pace():
    last = (
        PopJob.objects.filter(status=TaskStatus.DONE, file_ready_at__isnull=False, finished_at__isnull=False, previews_done__gt=0)
        .order_by("-finished_at").first()
    )
    if last is None:
        return DEFAULT_SECONDS_PER_PREVIEW
    try:
        state=delivery.read_manifest(last)
        elapsed=state["attempts"][-1]["render_seconds"]
        return max(elapsed/max(1,last.previews_done),.1)
    except (OSError,KeyError,ValueError):
        # Old jobs used file_ready_at as the preview start; retain their estimate semantics.
        return max((last.finished_at - last.file_ready_at).total_seconds() / last.previews_done, 0.1)


def record_download(job, user):
    with transaction.atomic():
        _audit("pop_download", job, user)


def _audit(event_type, job, user):
    record_event(
        AuditLog.Category.EXPORT, event_type, user=user, object_type="pop_job", object_id=job.pk,
        detail={
            "week": job.week_start.isoformat(), "village": job.village_id, "rm": job.retail_manager,
            "template": f"{job.template}:{job.template_version}", "slides": job.slide_count,
            "file_sha256": hashlib.sha256(file_path(job).read_bytes()).hexdigest(),
        },
    )
