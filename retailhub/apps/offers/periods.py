"""Actual periods and request-local selection; search dates do not select a baseline."""
from dataclasses import dataclass
from datetime import date
from django.db.models import Q
from django.http import Http404
from django.utils import timezone
from apps.accounts.access import allowed_villages
from apps.offers.models import OfferPeriod, OfferSubmission, LyOffer
from apps.stores.calendar import calendar_labels
from apps.stores.models import Store
from apps.stores import weeks


def visible_periods(user, kind=None):
    qs = OfferPeriod.objects.all()
    if kind:
        qs = qs.filter(kind=kind)
    allowed = allowed_villages(user)
    if allowed is not None:
        leases = Store.objects.filter(village_id__in=allowed).values("lease_id")
        qs = qs.filter(Q(submissions__lease_id__in=leases) | Q(history__village_id__in=allowed) |
            Q(kind="collection", submissions__isnull=True)) if allowed else qs.none()
    return qs.distinct()


def group_or_404(user, value, kind=None):
    if not str(value).isdigit():
        raise Http404("Invalid period")
    group = visible_periods(user, kind).filter(pk=value).first()
    if group is None:
        raise Http404("Period not found")
    return group


def parse_range(params, left="from", right="to"):
    first, last = params.get(left, ""), params.get(right, "")
    if not first and not last:
        return None
    try:
        start, end = date.fromisoformat(first), date.fromisoformat(last)
    except (ValueError, TypeError):
        raise ValueError("请选择完整、有效的开始和结束日期") from None
    if start > end:
        raise ValueError("开始日期不能晚于结束日期")
    return start, end


@dataclass(frozen=True)
class Selection:
    start: date
    end: date
    period: OfferPeriod | None = None
    custom: bool = False

    @property
    def label(self):
        return str(self.period) if self.period else f"{self.start:%Y/%m/%d}–{self.end:%Y/%m/%d}"

    @property
    def date_label(self):
        return f"{self.start:%Y/%m/%d}–{self.end:%Y/%m/%d}"

    @property
    def file_label(self):
        return f"{self.start:%Y%m%d}-{self.end:%Y%m%d}"

    @property
    def is_history(self):
        return self.period is not None and self.period.kind == OfferPeriod.Kind.HISTORY

    def historical_offers(self, allowed):
        rows = LyOffer.objects.all()
        if allowed is not None:
            rows = rows.filter(village_id__in=allowed)
        if self.is_history:
            return rows.filter(period=self.period)
        if self.custom:
            return rows.filter(period_start__lte=self.end, period_end__gte=self.start)
        return rows.none()

    def submissions(self):
        qs = OfferSubmission.objects.all()
        if self.period:
            return qs.filter(period=self.period)
        if self.custom:
            return qs.filter(week_start__lte=self.end, valid_until__gte=self.start)
        return qs.filter(week_start=self.start)


def current_selection(params, user, *, include_history=False):
    if value := params.get("period"):
        group = group_or_404(user, value, None if include_history else "collection")
        return Selection(group.start_date, group.end_date, group)
    if span := parse_range(params):
        return Selection(*span, custom=True)
    try:
        day = date.fromisoformat(params.get("week", "")) if params.get("week") else timezone.localdate()
    except ValueError:
        day = timezone.localdate()
    groups = visible_periods(user, "collection")
    exact = groups.filter(start_date=day)
    active = exact if exact.exists() else groups.filter(start_date__lte=day, end_date__gte=day)
    if active.count() > 1:
        return Selection(day, day, custom=True)
    group = active.first()
    if group:
        return Selection(group.start_date, group.end_date, group)
    start = weeks.week_start(day)
    return Selection(start, weeks.week_end(start))


def candidates(params, user):
    qs = visible_periods(user)
    if span := parse_range(params, "comp_from", "comp_to"):
        qs = qs.filter(start_date__lte=span[1], end_date__gte=span[0])
    if term := params.get("comp_search", "").strip():
        qs = qs.filter(Q(name__icontains=term) | Q(origin__icontains=term))
    return qs


def selected_baseline(params, user):
    return group_or_404(user, params["comparable"]) if params.get("comparable") else None


def members(group, user):
    """Complete authorized group preview, with no arbitrary record limit."""
    allowed = allowed_villages(user)
    stores = {s.lease_id: s for s in Store.objects.all() if allowed is None or s.village_id in allowed}
    rows = []
    for sub in group.submissions.select_related("offer").order_by("lease_id", "pk"):
        if sub.lease_id in stores:
            offer = getattr(sub, "offer", None)
            rows.append({"brand": stores[sub.lease_id].brand_name, "village": stores[sub.lease_id].village_id,
                "text": (offer.master_cn or offer.master_en) if offer else sub.offer_text,
                "dates": sub.validity, "ref": f"offer:{offer.pk}" if offer else "", "lease": sub.lease_id})
    for h in group.history.order_by("brand_name", "pk"):
        if allowed is None or h.village_id in allowed:
            rows.append({"brand": h.brand_name, "village": h.village_id, "text": h.offer_text,
                "dates": f"{h.period_start:%Y/%m/%d}–{h.period_end:%Y/%m/%d}", "ref": f"ly_offer:{h.pk}", "lease": h.lease_id or h.brand_key})
    return rows




def picker_link(params, key, value=None, *, start=None, end=None):
    """Server fallback links keep the same scope as the browser picker controller."""
    query = params.copy()
    for name in list(query):
        if name in ("job", "upload", "comp_run", "preview") or name.startswith("pick_"):
            query.pop(name, None)
    if key == "period" or key == "range":
        for name in ("week", "period", "from", "to"):
            query.pop(name, None)
    if key == "range":
        query["from"], query["to"] = str(start), str(end)
    else:
        query[key] = str(value)
    return "?" + query.urlencode()

def lookup_context(params, prefix, start="", end=""):
    """Search criteria are separate from the selected offer's actual validity."""
    keys = (f"{prefix}_from", f"{prefix}_to", f"{prefix}_search")
    explicit = any(key in params for key in keys)
    def canonical(value):
        try:
            return date.fromisoformat(str(value)).isoformat() if value else ""
        except ValueError:
            return ""
    first = canonical(params.get(keys[0], "") if explicit else start)
    last = canonical(params.get(keys[1], "") if explicit else end)
    return {"start": first, "end": last, "start_display": first.replace("-", "/"),
        "end_display": last.replace("-", "/"), "search": params.get(keys[2], "").strip()}

def selection_context(request, selection, *, groups=None):
    """Shared actual-period navigation; registered neighbours, not +/- a mutable n."""
    groups = visible_periods(request.user, "collection") if groups is None else groups
    keep = [(k, v) for k, vs in request.GET.lists() for v in vs if k not in ("period", "week", "from", "to", "job", "upload", "comp_run", "preview")]
    from django.utils.http import urlencode
    previous = groups.filter(start_date__lt=selection.start).order_by("-start_date", "pk").first()
    following = groups.filter(start_date__gt=selection.start).order_by("start_date", "pk").first()
    from collections import Counter
    from django.conf import settings
    items = list(groups)
    counts = Counter((p.start_date, p.end_date) for p in items)
    choices = [{"period": p, "url": picker_link(request.GET, "period", p.pk), "label": f"{p.start_date:%Y/%m/%d}–{p.end_date:%Y/%m/%d}" +
        (f" · {p.name or '#' + str(p.pk)}" if counts[p.start_date, p.end_date] > 1 else "")} for p in items]
    data = {"start": str(selection.start), "end": str(selection.end),
        "period": selection.period.pk if selection.period else None,
        "today": str(timezone.localdate()), "anchor": str(settings.OFFER_PERIOD_ANCHOR),
        "weeks": settings.OFFER_PERIOD_WEEKS, "businessWeeks": calendar_labels(),
        "periods": [{"id": p.pk, "start": str(p.start_date), "end": str(p.end_date)} for p in items]}
    return {"selection": selection, "current_periods": groups, "selection_keep": keep,
        "period_choices": choices, "period_picker_data": data,
        "period_lookup": lookup_context(request.GET, "period", selection.start, selection.end),
        "period_range_url": picker_link(request.GET, "range", start=selection.start, end=selection.end),
        "previous_period_url": "?" + urlencode(keep + [("period", previous.pk)]) if previous else "",
        "next_period_url": "?" + urlencode(keep + [("period", following.pk)]) if following else ""}
