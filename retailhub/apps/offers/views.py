import hashlib
import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.db import transaction
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_POST

from apps.accounts.access import allowed_villages, allows
from apps.audit.events import AuditWriteError, record_event
from apps.audit.models import AuditLog
from apps.offers import copy_trace, review, periods
from apps.offers.excel import XLSX, describe_filters, review_workbook
from apps.offers.models import Offer, ShopOffer
from apps.stores.models import Store
from apps.stores.scope import UNASSIGNED_RM, Scope, choice, choices
from apps.stores.weeks import parse_week, week_label

AUDIT_FAILED = gettext_lazy("The audit record could not be written, so nothing was saved. Please try again later")
# The three counts at the top of the page (Cassandra's v11 design), each a filter: (filter, summary key, tone).
# Click one to see only those rows, again to see everything.
STATUS_CHIPS = [
    ("submitted", "total", ""),
    ("need_review", "need_review", "warn"),
    ("missing", "missing_count", "quiet"),
]
ROW_ANCHOR = re.compile(r"offer-\d+")


def _page(request, selection=None):
    """The page's period, filters and rows, as Offer Overview and its Excel download both use them."""
    selection = selection or periods.current_selection(request.GET, request.user)
    week = selection.start
    allowed = allowed_villages(request.user)
    search = request.GET.get("search", "").strip()
    status = request.GET.get("status", "all")
    if status not in review.STATUS_FILTERS:
        status = "all"
    every = review.week_rows(week, (), allowed, selection=selection)
    if selection.custom:
        pairs = list(review.scope_pairs(every))
    else:
        expected = review.expected_stores(week, allowed, selection)
        pairs = [(village, rm or UNASSIGNED_RM) for village, rm in
                 expected.order_by().values_list("village_id", "retail_manager").distinct()]
    requested = Scope.from_query(request.GET, allowed)
    scope, lists = choices(pairs, requested)  # RM follows Village
    if selection.custom:
        # Include villages that only have imported history; do not invent an RM for those rows.
        villages = set(selection.historical_offers(allowed).order_by("village_id").values_list("village_id", flat=True).distinct())
        if villages:
            villages.update(option["value"] for option in lists[0]["options"])
            selected = tuple(v for v in requested.villages if v in villages)
            scope = Scope(selected, scope.rms if not selected or scope.villages else ())
            lists[0] = choice("village", selected, [
                {"value": v, "villages": "", "hidden": False} for v in sorted(villages)
            ])
            if selected and not any(v in selected for v, _ in pairs):
                lists[1] = choice("rm", (), [])
    rows = review.narrow(every, scope, search)
    summary = review.week_summary(week, scope, rows, search, allowed, selection=selection)
    summary["missing_count"] = len(summary["missing"])
    shown = review.filter_rows(rows, status)
    # Stores that sent nothing come last, greyed (v11); with the Not Submitted filter, only they show.
    missing = summary["missing"] if status in ("all", "missing") else []
    if status == "missing":
        shown = []
    return week, allowed, search, status, scope, lists, summary, shown, missing


def _historical_offers(request, selection):
    """Imported offers are visible by village even without a matching store or Master."""
    allowed = allowed_villages(request.user)
    records = selection.historical_offers(allowed)
    every = review.historical_rows(list(records.order_by("-period_start", "period_name", "brand_name", "pk")), allowed)
    requested = Scope.from_query(request.GET, allowed)
    scope, lists = choices(((row.record.village_id, row.rm) for row in every), requested)
    search = request.GET.get("search", "").strip()
    return {
        "historical_rows": [row for row in every
                            if (not requested.villages or row.record.village_id in requested.villages)
                            and (selection.custom or not scope.rms or row.rm in scope.rms)
                            and (not search or search.casefold() in row.brand.casefold()
                                 or search.casefold() in row.record.brand_key.casefold())],
        "scope": scope,
        "lists": lists,
        "search": search,
    }


@login_required
@permission_required("offers.view_offer", raise_exception=True)
def review_list(request):
    try:
        selection = periods.current_selection(request.GET, request.user, include_history=True)
        navigation = periods.selection_context(request, selection, groups=periods.visible_periods(request.user))
        if selection.is_history:
            request.selected_imported_period = True
            return render(request, "offers/review.html", {
                **navigation, **_historical_offers(request, selection), "history_selected": True,
                "week": selection.start, "status": "all",
            })
        week, allowed, search, status, scope, lists, summary, shown, missing = _page(request, selection)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    history_rows = _historical_offers(request, selection)["historical_rows"] if selection.custom else []
    base = [(k, v) for k in ("period", "from", "to") for v in request.GET.getlist(k)] + [("week", week.isoformat()), *scope.params(), *([("search", search)] if search else [])]

    def chip(key, count, tone=""):
        active = key == status
        return {"key": key, "label": review.STATUS_FILTERS[key], "count": summary[count], "tone": tone,
                "active": active, "query": urlencode(base + ([] if active else [("status", key)]))}  # again: all

    return render(request, "offers/review.html", {
        **navigation,
        "historical_rows": history_rows,
        "week": week, "selection": selection,
        "scope": scope,
        "lists": lists,
        "search": search,
        "status": status,
        "chips": [chip(key, count, tone) for key, count, tone in STATUS_CHIPS],
        # Each row with the one after it: a successful save scrolls on to the next row.
        "lines": [(row, shown[i + 1].offer.pk if i + 1 < len(shown) else row.offer.pk) for i, row in enumerate(shown)],
        "rows": shown,
        "missing": missing,
        "not_open": [] if selection.custom else review.not_open(week, allowed, scope.villages, selection=selection),
        "summary": summary,
        "can_edit": request.user.has_perm("offers.change_offer"),
        "edit_categories": copy_trace.CATEGORIES,
        "back": request.get_full_path(),
        "export_query": request.GET.urlencode(),
    })


@login_required
@permission_required("offers.view_offer", raise_exception=True)
def review_export(request):
    """Offer Overview as Excel: the period, filters and rows on the page (v11 4.2)."""
    try:
        week, allowed, search, status, scope, lists, summary, shown, missing = _page(request)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    selection = periods.current_selection(request.GET, request.user)
    content = review_workbook(week, shown, missing, request.user, describe_filters(scope, search, review.STATUS_FILTERS[status]), selection=selection)
    file_name = f"Offer_Overview_{selection.file_label}.xlsx"
    try:
        record_event(
            AuditLog.Category.EXPORT, "excel_export", object_type="offer_overview",
            detail={"week_start": week.isoformat(), "filters": {"village": list(scope.villages), "rm": list(scope.rms),
                    "search": search, "status": status}, "rows": len(shown) + len(missing),
                    "file_name": file_name, "sha256": hashlib.sha256(content).hexdigest()},
        )
    except AuditWriteError:  # no audit record, no file
        messages.error(request, _("The audit record could not be written, so nothing was downloaded. Please try again later"))
        return redirect(f"{reverse('offers:review')}?{request.GET.urlencode()}")
    response = HttpResponse(content, content_type=XLSX)
    response["Content-Disposition"] = f'attachment; filename="{file_name}"'
    return response


def _back(request, done=False):
    """Back to the review page. After a successful action, scroll on to the row named in `then`."""
    target = request.POST.get("next", "")
    then = request.POST.get("then", "")
    if done and ROW_ANCHOR.fullmatch(then):
        target = f"{target.split('#')[0]}#{then}"
    if url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(target)
    return redirect("offers:review")


def _offer(request, offer_id):
    """The offer, if it is in a village the user may see; other villages' offers don't exist for them."""
    offer = get_object_or_404(Offer.objects.select_related("submission").select_for_update(of=("self",)), pk=offer_id)
    village = Store.objects.filter(pk=offer.submission.lease_id).values_list("village_id", flat=True).first() or ""
    if not allows(allowed_villages(request.user), village):
        raise Http404
    return offer


def _latest_offer_url(offer):
    """Start from a clean filter state, since the upstream dates may have moved the row."""
    submission = offer.submission
    if submission.period_id:
        query = {"period": submission.period_id}
    else:
        query = {"week": submission.week_start.isoformat()}
    return f"{reverse('offers:review')}?{urlencode(query)}#offer-{offer.pk}"


@require_POST
@login_required
@permission_required("offers.change_offer", raise_exception=True)
def confirm(request, offer_id):
    action = request.POST.get("source_action", "")
    as_json = request.headers.get("Accept") == "application/json"

    def complete(done=False):
        response = _back(request, done=done)
        return JsonResponse({"redirect": response.url}) if as_json else response

    try:
        with transaction.atomic():
            offer = _offer(request, offer_id)
            brand = review.brand_of(offer)
            expected_version = request.POST.get("source_version")
            if expected_version is None:
                # Old native tabs must reload even if another administrator already resolved the latest review.
                if ShopOffer.objects.filter(pk=offer.submission.source_id).exists():
                    raise review.UpstreamConflict()
            elif expected_version != str(offer.submission.source_version):
                raise review.UpstreamConflict()
            values = dict(text_cn=request.POST.get("text_cn", ""), text_en=request.POST.get("text_en", ""),
                          promote=request.POST.get("promote") == "on",
                          revision=copy_trace.revision(offer, request.user, request.POST))
            if offer.upstream_review or action:
                warnings = review.resolve_upstream(offer, request.user, action=action or "edit",
                                                  version=request.POST.get("source_review_version"), **values)
            else:
                if request.POST.get("source_review_version"):
                    raise review.UpstreamConflict()
                warnings = review.confirm(offer, request.user, **values)
    except review.UpstreamConflict as exc:
        latest = _latest_offer_url(offer)
        if as_json:
            return JsonResponse({"code": "upstream_conflict", "message": str(exc), "latest_url": latest}, status=409)
        messages.error(request, str(exc))
        return redirect(latest)
    except review.ReviewError as exc:
        if as_json:
            return JsonResponse({"message": str(exc)}, status=422)
        messages.error(request, _("%(brand)s: %(problem)s") % {"brand": brand, "problem": exc})
    except AuditWriteError:
        if as_json:
            return JsonResponse({"message": str(AUDIT_FAILED)}, status=500)
        messages.error(request, AUDIT_FAILED)
    else:
        if offer.trace_gap:
            messages.warning(request, _("Saved, but the copy history is incomplete. Contact support."))
        if action == "retry":
            messages.success(request, _("AI draft queued for retry."))
            return complete()
        if action == "keep":
            messages.success(request, _("Kept the current Master Offer and marked the upstream change reviewed."))
            return complete(done=True)
        if offer.review_status == Offer.ReviewStatus.NO_OFFER:
            messages.success(request, _("Saved: %(brand)s has no offer this period (no copy)") % {"brand": brand})
            return complete(done=True)
        messages.success(request, _("Saved: %(brand)s") % {"brand": brand})
        for warning in warnings:
            messages.warning(request, _("%(brand)s: %(warning)s (saved: please check)") % {"brand": brand, "warning": warning})
        return complete(done=not warnings)  # with warnings, stay on the card to check it
    return complete()
