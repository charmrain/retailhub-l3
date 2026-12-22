"""Edit POP (Cassandra's v11 design 6.5, system design 8.2): a store's POP page changed for one period's
POPs only. The Master Offer remains the AI copy or Retail's saved copy on Offer Overview (Offer Strength
Review compares that); generating prints the edit instead (PopEdit > Master Offer > nothing). An
attention flag does not block a POP; the store must have copy and be included in POP. Saved and removed with an audit record each; no audit record, no change."""

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.audit.events import record_event
from apps.audit.models import AuditLog
from apps.pop import sketch
from apps.pop.errors import PopError
from apps.pop.generator import Page
from apps.pop.logos import logo_for, logo_paths, logo_scales
from apps.pop.models import PopEdit, PopLogoEdit


def edits_for(week, leases, period=None):
    """{lease_id: PopEdit} for the stores' POP pages of the period."""
    from apps.offers.models import OfferPeriod
    if period is None:
        groups = OfferPeriod.objects.filter(kind="collection", start_date=week)
        period = groups.first() if groups.count() == 1 else None
    from django.db.models import Q
    query = Q(period=period)
    # Pre-feature edits have no group FK. Only a unique same-start period may inherit them.
    if period is not None and OfferPeriod.objects.filter(kind="collection", start_date=week).count() == 1:
        query |= Q(period__isnull=True)
    matches = PopEdit.objects.filter(query, week_start=week, lease_id__in=list(leases))
    return {edit.lease_id: edit for edit in sorted(matches, key=lambda edit: (edit.period_id is not None, edit.pk))}


def page_texts(entry, edit=None):
    """(brand name, Chinese, English) the store's POP page prints: the edit, else the Master Offer."""
    if edit is not None:
        return edit.brand_name or entry.store.brand_name, edit.text_cn, edit.text_en
    return entry.store.brand_name, entry.offer.master_cn, entry.offer.master_en


def logo_sizes(template, entries):
    """One lookup for the included stores; never inherit a same-start period's settings."""
    if template is None:
        return {}
    keys = [(e.offer.submission.period_id, e.store.lease_id) for e in entries if e.included]
    rows = PopLogoEdit.objects.filter(template=template, period_id__in={p for p, _ in keys},
                                      lease_id__in=[lease for _, lease in keys])
    sizes = {(p, lease): percent for p, lease, percent in rows.values_list("period_id", "lease_id", "percent")}
    return {lease: sizes[p, lease] for p, lease in keys if (p, lease) in sizes}


def logo_percent(value):
    try:
        percent = int(value)
    except (TypeError, ValueError):
        percent = 0
    if not 50 <= percent <= 200 or percent % 5:
        raise PopError(_("Choose a logo size from 50% to 200% in steps of 5%."))
    return percent


@transaction.atomic
def save_logo(template, entry, user, percent):
    key = dict(period_id=entry.offer.submission.period_id, template_id=template.pk, lease_id=entry.store.lease_id)
    if percent == 100:
        # No override: follow future brand and template changes.
        PopLogoEdit.objects.filter(**key).delete()
    else:
        if not logo_for(entry.store, logo_paths([entry.store])):
            raise PopError(_("This store has no logo to resize."))
        PopLogoEdit.objects.update_or_create(**key, defaults={"percent": percent})
    record_event(AuditLog.Category.CHANGE, "pop_logo_resize", user=user, object_type="offer",
                 object_id=entry.offer.pk, detail={**key, "percent": percent})


def page_for(entry, brand_name, text_cn, text_en, *, logo_percent=100):
    """A generator Page for the store with these texts, its brand's logo and display size."""
    logos, scales = logo_paths([entry.store]), logo_scales([entry.store])
    return Page(brand_name or entry.store.brand_name, text_cn, text_en, logo_for(entry.store, logos),
                logo_for(entry.store, scales) or 1.0, mechanics=entry.offer.mechanics or (), logo_percent=logo_percent)


def save(week, entry, user, *, brand_name, text_cn, text_en):
    """Save the store's POP edit for the period. Raises PopError when the copy is incomplete."""
    text_cn, text_en, brand_name = text_cn.strip(), text_en.strip(), brand_name.strip()
    if not text_cn or not text_en:
        raise PopError(_("Fill in both Chinese and English for the POP"))
    offer = entry.offer
    with transaction.atomic():
        edit, created = PopEdit.objects.update_or_create(
            period=entry.offer.submission.period, week_start=week, lease_id=entry.store.lease_id,
            defaults={"brand_name": "" if brand_name == entry.store.brand_name else brand_name, "text_cn": text_cn,
                      "text_en": text_en, "master_cn": offer.master_cn, "master_en": offer.master_en,
                      "updated_by": user, "updated_at": timezone.now()},
        )
        record_event(
            AuditLog.Category.CHANGE, "pop_edit_save", user=user, object_type="pop_edit", object_id=edit.pk,
            detail={"lease_id": edit.lease_id, "week_start": str(week), "created": created, "brand_name": edit.brand_name,
                    "text_cn": text_cn, "text_en": text_en, "master_cn": offer.master_cn, "master_en": offer.master_en},
        )
    return edit


def remove(week, entry, user):
    """Back to the Master Offer for the store's POP page. False when there was no edit."""
    with transaction.atomic():
        edit = PopEdit.objects.filter(period=entry.offer.submission.period, week_start=week, lease_id=entry.store.lease_id).first()
        if edit is None:
            return False
        record_event(
            AuditLog.Category.CHANGE, "pop_edit_remove", user=user, object_type="pop_edit", object_id=edit.pk,
            detail={"lease_id": edit.lease_id, "week_start": str(week), "text_cn": edit.text_cn, "text_en": edit.text_en},
        )
        edit.delete()
    return True


def draw(template, entry, brand_name, text_cn, text_en, *, logo_percent=100):
    """JPEG bytes: a quick picture of the store's POP page with these texts in the template (sketch.draw_page)."""
    page = page_for(entry, brand_name, text_cn, text_en, logo_percent=logo_percent)
    return sketch.draw_page(template, page)
