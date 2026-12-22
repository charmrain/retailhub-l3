"""Comparable Period report: request-local group selection, explicit POST calculation."""
import hashlib
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import ValidationError
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse, Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST
from apps.accounts.access import allowed_villages
from apps.audit.events import AuditWriteError, record_event
from apps.audit.models import AuditLog
from apps.offers import periods
from apps.reports import overview
from apps.reports.excel import overview_workbook

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
RESULT_TONES = {"stronger": "ok", "similar": "warn", "weaker": "bad", "needs_review": "accent", "no_ly": "quiet", "missing": "quiet"}


def _page(request):
    selection = periods.current_selection(request.GET, request.user, include_history=True)
    baseline = periods.selected_baseline(request.GET, request.user)
    rows = overview.selection_rows(selection, allowed_villages(request.user), baseline, request.GET)
    filters, choices = overview.filter_choices(rows, overview.Filters.from_query(request.GET))
    if selection.is_history:
        request.selected_imported_period = True
    in_scope = overview.apply_filters(rows, filters, include_result=False)
    return selection, baseline, filters, choices, in_scope


def _can_compare(selection, rows):
    return not selection.is_history and (not any(isinstance(row, overview.ImportedOverviewRow) for row in rows)
                                         or any(row.offer for row in rows))


def _query(request, **changes):
    query = request.GET.copy()
    for name, value in changes.items():
        query.pop(name, None)
        if value:
            query[name] = value
    return query.urlencode()


@login_required
@permission_required("offers.view_offer", raise_exception=True)
def overview_page(request):
    if "preview" in request.GET:
        clean = request.GET.copy()
        clean.pop("preview", None)
        return redirect(request.path + ("?" + clean.urlencode() if clean else ""))
    try:
        selection, baseline, filters, choices, in_scope = _page(request)
        periods.parse_range(request.GET, "comp_from", "comp_to")
        groups = list(periods.visible_periods(request.user))
        for group in groups:
            group.picker_url = periods.picker_link(request.GET, "comparable", group.pk)
    except (ValueError, ValidationError) as exc:
        return HttpResponseBadRequest(str(exc))
    for row in in_scope:
        if row.offer:
            row.choice_keep = [(k, v) for k, vs in request.GET.lists() for v in vs if k != f"pick_{row.offer.pk}"]
            row.chosen_ref = request.GET.get(f"pick_{row.offer.pk}", "")
    summary = overview.summarize(in_scope)
    submitted = [row for row in in_scope if row.result in overview.SUBMITTED_RESULTS]
    summary["stores"] = len({row.lease_id for row in submitted if row.store})
    total_brands = len({row.brand.casefold() for row in submitted}) if any(isinstance(row, overview.ImportedOverviewRow) for row in submitted) else summary["stores"]
    summary["offer_rows"] = sum(1 for r in in_scope if r.has_source)
    chips = [{"key": "", "label": _("Total Brands"), "count": total_brands, "tone": "", "active": not filters.result,
        "query": _query(request, result="")}]
    chips += [{"key": key, "label": overview.RESULT_LABELS[key], "count": summary[key], "tone": RESULT_TONES.get(key, ""),
        "active": filters.result == key, "query": _query(request, result="" if filters.result == key else key)} for key in overview.MAIN_RESULTS]
    others = [{"label": overview.RESULT_LABELS[key], "count": summary[key],
        "query": _query(request, result="" if filters.result == key else key)} for key in overview.RESULT_LABELS
        if key not in overview.MAIN_RESULTS and summary[key]]
    picker_keep = [(k, v) for k, vs in request.GET.lists() for v in vs if k not in ("comparable", "comp_from", "comp_to", "comp_search", "preview", "comp_run", "job", "upload") and not k.startswith("pick_")]
    from apps.offers.models import ComparableRun
    from apps.pop import tasks
    run = None
    if request.GET.get("comp_run", "").isdigit():
        run = ComparableRun.objects.filter(pk=request.GET["comp_run"], user=request.user, period=baseline).first()
        if run and run.context.get("current_scope") != {"start": str(selection.start), "end": str(selection.end), "period": selection.period.pk if selection.period else None}:
            run = None
        if run:
            tasks.mark_interrupted(ComparableRun.objects.filter(pk=run.pk))
            run.refresh_from_db()
    from apps.offers.review import not_open
    outsiders = not_open(selection.start, allowed_villages(request.user), filters.village, selection=selection) if not (selection.custom or selection.is_history) else []
    reset_query = request.GET.copy()
    for k in ("village", "rm", "segment", "search", "result"):
        reset_query.pop(k, None)
    return render(request, "reports/overview.html", {**periods.selection_context(request, selection, groups=periods.visible_periods(request.user)), "week": selection.start, "selection": selection, "baseline": baseline,
        "groups": groups, "can_compare": _can_compare(selection, in_scope),
        "comparable_lookup": periods.lookup_context(request.GET, "comp", baseline.start_date if baseline else "", baseline.end_date if baseline else ""),
        "picker_keep": picker_keep, "filters": filters, "summary": summary,
        "choices": [c for c in choices if c["name"] != "segment"], "chips": chips, "others": others,
        "rows": overview.apply_filters(in_scope, filters), "export_query": request.GET.urlencode(),
        "query_keep": [(k, v) for k, vs in request.GET.lists() for v in vs if k not in ("job", "upload")],
        "comparison_run": run, "not_open": outsiders, "reset_query": reset_query.urlencode(),
        "compare_url": reverse("reports:compare") + "?" + request.GET.urlencode()})


@login_required
@permission_required("offers.view_offer", raise_exception=True)
@require_POST
def compare_selected(request):
    from apps.offers.comparable_tasks import start
    try:
        selection, baseline, filters, choices, rows = _page(request)
        if not baseline:
            return HttpResponseBadRequest("请先选择对照组")
        if not _can_compare(selection, rows):
            return HttpResponseBadRequest(_("Automatic comparison only runs on submitted offers."))
        run = start(request.user, baseline, rows, request.GET, selection=selection)
    except (ValueError, ValidationError) as exc:
        return HttpResponseBadRequest(str(exc))
    except AuditWriteError as exc:
        messages.error(request, str(exc))
        return redirect(reverse("reports:overview") + "?" + request.GET.urlencode())
    return redirect(reverse("reports:overview") + "?" + _query(request, comp_run=str(run.pk)))



@login_required
@permission_required("offers.view_offer", raise_exception=True)
def overview_export(request):
    try:
        selection, baseline, filters, choices, rows = _page(request)
    except (ValueError, ValidationError) as exc:
        return HttpResponseBadRequest(str(exc))
    rows = overview.apply_filters(rows, filters)
    content = overview_workbook(selection.start, rows, filters, request.user, selection=selection, baseline=baseline)
    file_name = f"Offer_Strength_{selection.file_label}_CP-{baseline.pk if baseline else 'none'}.xlsx"
    try:
        record_event(AuditLog.Category.EXPORT, "excel_export", object_type="overview", user=request.user,
            detail={"week_start": str(selection.start), "end_date": str(selection.end), "comparable": baseline.pk if baseline else None,
                "context": request.GET.dict(), "filters": filters.as_dict(), "rows": len(rows), "file_name": file_name, "sha256": hashlib.sha256(content).hexdigest()})
    except AuditWriteError as exc:
        messages.error(request, str(exc))
        return redirect(reverse("reports:overview") + "?" + request.GET.urlencode())
    response = HttpResponse(content, content_type=XLSX)
    response["Content-Disposition"] = f'attachment; filename="{file_name}"'
    return response


@login_required
@permission_required("offers.view_offer", raise_exception=True)
def compare_status(request, run_id):
    from apps.offers.models import ComparableRun
    from apps.pop import tasks
    run = ComparableRun.objects.filter(pk=run_id, user=request.user).first()
    if not run:
        raise Http404
    periods.group_or_404(request.user, str(run.period_id))
    tasks.mark_interrupted(ComparableRun.objects.filter(pk=run.pk))
    run.refresh_from_db()
    response = JsonResponse({"status": run.status, "done": run.done, "total": len(run.offer_ids), "error": run.error})
    response["Cache-Control"] = "no-store"
    return response
