from collections import Counter
import hashlib
import json

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from apps.accounts.access import allowed_villages
from apps.audit.events import AuditWriteError
from apps.pop import edits, jobs, learn, library, logo_contrast, render as renderer, sketch, tasks
from apps.pop.errors import PopError
from apps.pop.generator import CHECK_LABELS
from apps.pop.logos import logo_for, logo_paths
from apps.pop.models import PopJob, PopTemplate, PopUpload
from apps.pop.selection import reason_label, week_entries
from apps.offers import periods
from apps.stores.brands import brand_group_key
from apps.stores.scope import Scope, choices
from apps.stores.weeks import parse_week

AUDIT_FAILED = gettext_lazy("The audit record could not be written, so nothing was done. Please try again later")
RECENT_JOBS = 20
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
FLAGS = {  # card marks: key, text
    "logo": gettext_lazy("No logo"), "overflow": gettext_lazy("Text doesn't fit"), "whole": gettext_lazy("Copy as one block"),
    "lowres": gettext_lazy("Low-resolution logo"), "changed": gettext_lazy("Offer changed since"),
    **CHECK_LABELS,  # page checks (generator.page_checks)
}


class TemplateUploadForm(forms.Form):
    name = forms.CharField(label=gettext_lazy("Template name"), max_length=100,
                           help_text=gettext_lazy("The name shown when choosing a template, e.g. “2026 Christmas A4”"))
    file = forms.FileField(label=gettext_lazy("Template file (.pptx)"))
    page = forms.IntegerField(
        label=gettext_lazy("Sample page"), required=False, min_value=1,
        help_text=gettext_lazy("Fill in a page number to use only that page's design. Left empty, each design in the file (pages with the same background) becomes a template"),
    )

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if not upload.name.lower().endswith(".pptx"):
            raise forms.ValidationError(_("Upload a PowerPoint .pptx file"))
        if upload.size > settings.POP_TEMPLATE_MAX_MB * 1024 * 1024:
            raise forms.ValidationError(_("The template file is over %(mb)s MB") % {"mb": settings.POP_TEMPLATE_MAX_MB})
        self.content = upload.read()
        return upload


def _scope(source):
    """The POP page's period and ticked villages and RMs, carried to the template pages and back:
    [(name, value), ...]."""
    return [("week", source.get("week", ""))] + ([("period", source["period"])] if source.get("period") else []) + [(name, value) for name in ("village", "rm") for value in source.getlist(name) if value]


def _back(scope, template, **extra):
    params = [*scope, ("template", template), *((name, value) for name, value in extra.items() if value)]
    return f"{reverse('pop:index')}?{urlencode([(name, value) for name, value in params if value])}"


def _may_disable(user, template):
    return template.uploaded_by_id == user.pk or user.has_perm("pop.change_poptemplate")


def _page_url(week, scope, template, job=None):
    from apps.pop.models import PopJob
    period_id = PopJob.objects.filter(pk=job).values_list("period_id", flat=True).first() if job else None
    return _back([("week", week.isoformat()), *([( "period", str(period_id))] if period_id else []), *scope.params()], template, job=job)


def _wants_json(request):
    return "application/json" in request.headers.get("Accept", "")


def _visible_jobs(user):
    return jobs.visible_jobs(allowed_villages(user))


def _job_or_404(request, job_id):
    """A job of a village the user may see (decks of all villages: only for users who see all)."""
    return get_object_or_404(_visible_jobs(request.user), pk=job_id)


def _item_flags(item):
    flags = []
    if item.logo_missing:
        flags.append("logo")
    if item.overflow:
        flags.append("overflow")
    if not item.itemized:
        flags.append("whole")
    if item.logo_low_res:
        flags.append("lowres")
    if item.changed:
        flags.append("changed")
    return flags + [note for note in item.notes if note in FLAGS]


def _flag_labels(keys, item):
    labels = [(key, str(FLAGS[key])) for key in keys]
    if item and "bilingual" in keys:
        details = [note.removeprefix("bilingual-detail:") for note in item.notes
                   if note.startswith("bilingual-detail:")]
        if details:
            labels = [(key, text + ": " + " · ".join(details) if key == "bilingual" else text)
                      for key, text in labels]
    return labels


def _job_row(job):
    items = list(job.items.all())
    return {
        "job": job,
        "villages": jobs.village_label(job),
        "rm": jobs.rm_label(job),
        "progress": jobs.progress(job),
        "overflow": sum(item.overflow for item in items),
        "logo_missing": sum(item.logo_missing for item in items),
        "whole_copy": sum(not item.itemized for item in items),
        "low_res": sum(item.logo_low_res for item in items),
        "changed": sum(item.changed for item in items),
        "checks": sum(1 for item in items if item.notes),
    }


def _picture_url(job, item):
    return reverse("pop:job_picture", args=[job.pk, item.page])



def _template_picture_version(template):
    # Same template bytes can have new engine policy/area/trial output. Version the URL so
    # a browser's cached image cannot masquerade as the new trial after a successful refresh.
    identity=[template.version,template.preview_at.isoformat() if template.preview_at else "",
              (template.summary or {}).get("layout_policy",""),template.layout_adjust]
    return hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()[:16]


def _template_picture_url(template,name):
    return reverse("pop:template_picture",args=[template.pk,name])+"?"+urlencode({"v":_template_picture_version(template)})

def _template_tile(template, user=None):
    ready = template.preview_status == "ready"
    return {
        "template": template,
        "can_change": bool(user) and _may_disable(user, template),  # 调整 on the tile; else only its trial
        "picture": _template_picture_url(template, "sample") if ready else "",
        "pending": template.preview_status in ("", "pending"),
        "note": template.preview_note,
        "status_url": reverse("pop:template_previews", args=[template.pk]),
    }


def _template_pictures(template):
    if template.preview_status != "ready":
        return []
    return [_template_picture_url(template, name) for name in library.PREVIEW_NAMES[1:]
            if library.preview_picture(template, name)]


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
def index(request):
    try:
        selection = periods.current_selection(request.GET, request.user)
    except ValueError as exc:
        return HttpResponse(str(exc), status=400)
    if selection.custom:
        options = periods.visible_periods(request.user, "collection").filter(
            start_date__lte=selection.end, end_date__gte=selection.start)
        return render(request, "pop/choose_period.html", {
            **periods.selection_context(request, selection, groups=options), "pop_single": True})
    week = selection.start
    allowed = allowed_villages(request.user)
    tasks.mark_interrupted(PopJob.objects.all())
    tasks.mark_interrupted(PopUpload.objects.all())
    templates = library.available()
    for option in templates:
        library.start_previews(option)  # templates from before previews, or whose drawing was cut off

    every = week_entries(week, Scope(), allowed, period=selection.period)
    scope, lists = choices([(e.store.village_id, e.store.rm_display) for e in every], Scope.from_query(request.GET, allowed))
    entries = [entry for entry in every if scope.matches(entry.store.village_id, entry.store.rm_display)]
    visible = _visible_jobs(request.user)
    highlight = request.GET.get("job", "")
    shown = None
    if highlight.isdigit():
        shown = visible.filter(pk=highlight).first()
    if shown and shown.period_id != (selection.period.pk if selection.period else None):
        legacy_same_period = shown.period_id is None and shown.week_start == week and periods.visible_periods(request.user, "collection").filter(start_date=week).count() == 1
        if not legacy_same_period:
            shown = None
    template = request.GET.get("template", "")
    if not template and templates:
        previous = shown or jobs.latest_for_scope(visible, week, scope, allowed, None, period=selection.period)
        template = next((option.slug for option in templates if previous and option.pk == previous.source_template_id),
                        templates[0].slug)
    selected = next((option for option in templates if option.slug == template), None)
    if shown is None and selected:
        shown = jobs.latest_for_scope(visible, week, scope, allowed, selected, period=selection.period)
    items = {item.lease_id: item for item in shown.items.select_related("offer")} if shown and shown.file_ready else {}

    # Never borrow a narrower deck's pictures or claim it covers All. For previously
    # printed stores we can still show the selected template with current saved copy.
    sketch_leases = set()
    if selected and selection.period and not (shown and shown.running):
        if shown and shown.file_ready:
            if shown.source_template_id == selected.pk:
                sketch_leases = set(items)
        else:
            previous = visible.filter(period=selection.period, week_start=week, file_ready_at__isnull=False)
            sketch_leases = set(previous.order_by().values_list("items__lease_id", flat=True).distinct())
    logos = logo_paths([entry.store for entry in entries if entry.included])
    logo_sizes = edits.logo_sizes(selected, entries)
    can_fix_logos = request.user.has_perm("pop.change_brandlogo")
    pop_edits = edits.edits_for(week, [entry.store.lease_id for entry in entries if entry.included], period=selection.period)
    cards = []
    for entry in entries:
        item = items.get(entry.store.lease_id) if entry.included else None
        if not entry.included:
            flags = []
        elif item:
            flags = _item_flags(item)
        else:
            flags = ["logo"] if logo_for(entry.store, logos) is None else []
        picture = _picture_url(shown, item) if item and jobs.preview_path(shown, item.page) else ""
        logo_url = ""
        if can_fix_logos and ("logo" in flags or "lowres" in flags):  # straight to the brand on 品牌 Logo
            logo_url = f"{reverse('logos:brand')}?{urlencode({'b': brand_group_key(entry.store.brand_name)})}"
        has_logo = logo_for(entry.store, logos) is not None
        percent = logo_sizes.get(entry.store.lease_id, 100)
        # A saved resize is a sketch until a new deck contains it. Never replace a job's own picture.
        pending = bool(has_logo and selected and entry.included and
                       (not item or shown.source_template_id == selected.pk) and
                       percent != (item.logo_percent if item else 100))
        fallback = entry.included and not picture and not pending and entry.store.lease_id in sketch_leases
        if pending or fallback:
            query = urlencode({"period": entry.offer.submission.period_id, "template": selected.slug,
                               "lease": entry.store.lease_id, "saved": 1})
            picture = f"{reverse('pop:edit_sketch')}?{query}"
        edit = pop_edits.get(entry.store.lease_id) if entry.included else None
        brand_name, text_cn, text_en = edits.page_texts(entry, edit) if entry.included else ("", "", "")
        cards.append({
            "entry": entry, "item": item, "flags": _flag_labels(flags, item), "flag_keys": " ".join(flags),
            "picture": picture, "sketch": fallback, "page": item.page if item else "", "logo_url": logo_url,
            # Edit POP: what the page prints, whether it was edited, and whether the offer changed since
            "edit": edit, "edit_stale": bool(edit and edit.master_changed(entry.offer)),
            "pop_brand": brand_name, "pop_cn": text_cn, "pop_en": text_en,
            "has_logo": has_logo, "logo_percent": percent, "logo_pending": pending,
        })
    included = [card for card in cards if card["entry"].included]
    skipped = [card for card in cards if not card["entry"].included]
    upload = None
    upload_id = request.GET.get("upload", "")
    if upload_id.isdigit():
        upload = PopUpload.objects.filter(pk=upload_id, created_by=request.user).first()

    recent = [_job_row(job) for job in visible.select_related("created_by").prefetch_related("items__offer")[:RECENT_JOBS]]
    return render(request, "pop/index.html", {
        **periods.selection_context(request, selection),
        "week": week, "selection": selection, "pop_single": True,
        "current_periods": periods.visible_periods(request.user, "collection"),
        "selection_keep": [(k, v) for k, vs in request.GET.lists() for v in vs if k not in ("period", "week", "from", "to", "job")],
        "scope": scope,
        "lists": lists,
        "scope_query": urlencode([("week", week.isoformat()), *([( "period", str(selection.period.pk))] if selection.period else []), *scope.params()]),
        "scope_fields": [("week", week.isoformat()), *(([("period", str(selection.period.pk))]) if selection.period else []), *scope.params()],
        "template": template,
        "templates": templates,
        "tiles": [_template_tile(option, request.user) for option in templates],
        "selected_template": selected,
        "selected_pictures": _template_pictures(selected) if selected else [],
        "template_rows": library.describe(selected.summary) if selected else [],
        "template_warnings": (selected.summary.get("warnings") or []) if selected else [],
        "can_upload": request.user.has_perm("pop.add_poptemplate"),
        "pending_templates": library.pending_for(request.user) if request.user.has_perm("pop.add_poptemplate") else [],
        "can_disable": bool(selected) and _may_disable(request.user, selected),
        "deviations": library.describe_deviations(selected) if selected else [],
        "cards": included + skipped,
        "included": included,
        "logo_missing": sum(1 for card in included if any(key == "logo" for key, _ in card["flags"])),
        "flagged": sum(1 for card in included if card["flags"]),
        "skipped": skipped,
        "skip_reasons": [(reason_label(reason), count) for reason, count in Counter(card["entry"].reason for card in skipped).most_common()],
        "can_fix_logos": can_fix_logos,
        "shown_job": shown,
        "preview_caption": _preview_caption(shown),
        "shown_progress": jobs.progress(shown) if shown else None,
        "previews_available": renderer.available(),
        "upload": library.upload_progress(upload) if upload else None,
        "jobs": recent,
        "highlight": highlight,
    })


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_POST
def generate(request):
    """Start making the deck in the background; the page follows its progress (job_status)."""
    try:
        selection = periods.current_selection(request.POST, request.user)
    except ValueError as exc:
        return HttpResponse(str(exc), status=400)
    if selection.custom:
        return HttpResponse("请先选择本次生成的一个收集期", status=400)
    week = selection.start
    template = request.POST.get("template", "")
    allowed = allowed_villages(request.user)
    scope = Scope.from_query(request.POST, allowed)  # villages the user may not see are left out
    try:
        job = jobs.start(request.user, week, scope, allowed, template, period=selection.period)
    except PopError as exc:
        return _refuse(request, str(exc), _page_url(week, scope, template))
    return _started(request, job, _page_url(week, scope, template, job=job.pk))


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_POST
def retry(request, job_id):
    job = _job_or_404(request, job_id)
    template = job.source_template.slug if job.source_template else ""
    back = _page_url(job.week_start, jobs.deck_scope(job), template)
    try:
        new = jobs.retry(job, request.user, allowed_villages(request.user))
    except PopError as exc:
        return _refuse(request, str(exc), back)
    return _started(request, new, _page_url(job.week_start, jobs.deck_scope(job), template, job=new.pk))


def _refuse(request, message, back):
    if _wants_json(request):
        return JsonResponse({"error": message}, status=400)
    messages.error(request, message)
    return redirect(back)


def _started(request, job, page):
    if _wants_json(request):
        job.refresh_from_db()  # how far it got already (all the way when the work runs in the request)
        return JsonResponse(_status(job))
    return redirect(page)


def _preview_caption(job):
    if job is None or not job.file_ready:
        return ""
    when = timezone.localtime(job.finished_at or job.file_ready_at or job.created_at).strftime("%m/%d %H:%M")
    return (_("POP generated %(when)s") % {"when": when} + " "
            + _("(template “%(name)s”)") % {"name": job.template} + ". ")


def _status(job):
    """A job's progress as the page reads it: also, once the PPT is there, each store's page and marks."""
    data = jobs.progress(job)
    data["preview_caption"] = _preview_caption(job)
    data["template_slug"] = job.source_template.slug if job.source_template else ""
    data["status_url"] = reverse("pop:job_status", args=[job.pk])
    data["download_url"] = reverse("pop:download", args=[job.pk]) if job.file_ready else ""
    data["retry_url"] = reverse("pop:retry", args=[job.pk])
    data["items"] = {}
    if job.file_ready:
        for item in job.items.select_related("offer"):
            data["items"][item.lease_id] = {
                "page": item.page,
                "logo_percent": item.logo_percent,
                "picture": _picture_url(job, item) if item.page <= job.previews_done else "",
                "flags": _flag_labels(_item_flags(item), item),
            }
    return data


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_GET
@never_cache
def job_status(request, job_id):
    job = _job_or_404(request, job_id)
    if tasks.mark_interrupted(PopJob.objects.filter(pk=job.pk)):
        job.refresh_from_db()
    return JsonResponse(_status(job))


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_GET
def job_picture(request, job_id, page):
    """One page's preview picture: for those who may download the deck (its village), as the deck."""
    job = _job_or_404(request, job_id)
    path = jobs.preview_path(job, page)
    if path is None:
        raise Http404
    response = FileResponse(path.open("rb"), content_type="image/jpeg")
    response["Cache-Control"] = "private, max-age=86400"
    return response


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
def download(request, job_id):
    job = _job_or_404(request, job_id)
    path = jobs.file_path(job)
    if not job.file_ready:
        messages.error(request, _("The PPT isn't ready yet") if job.running else _("This POP wasn't finished: please try again"))
        return redirect("pop:index")
    if not path.is_file():
        messages.error(request, _("This file has been cleaned up: please generate it again"))
        return redirect("pop:index")
    try:
        jobs.record_download(job, request.user)
    except AuditWriteError:
        messages.error(request, AUDIT_FAILED)
        return redirect("pop:index")
    return FileResponse(path.open("rb"), as_attachment=True, filename=jobs.download_name(job))


@login_required
@permission_required("pop.add_poptemplate", raise_exception=True)
def upload_template(request):
    """Retail users bring their own template (system design 8.1): read and checked in the background,
    then on to its trial page (template_check); the page follows the stages (upload_status)."""
    scope = _scope(request.POST if request.method == "POST" else request.GET)
    form = TemplateUploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST":
        if form.is_valid():
            upload = library.start_upload(form.content, form.cleaned_data["name"], form.cleaned_data["page"], request.user)
            upload.refresh_from_db()  # how far it got already (all the way when the work runs in the request)
            if _wants_json(request):
                return JsonResponse(_upload_status(upload, scope))
            if upload.templates:
                return redirect(_check_url(upload.templates[0], scope))
            return redirect(_back(scope, "", upload=upload.pk))
        if _wants_json(request):
            return JsonResponse({"errors": {name: [str(e) for e in errors] for name, errors in form.errors.items()}}, status=400)
    return render(request, "pop/upload.html", {"form": form, "scope": scope, "back": _back(scope, "")})


def _upload_status(upload, scope):
    data = library.upload_progress(upload)
    data["status_url"] = f"{reverse('pop:upload_status', args=[upload.pk])}?{urlencode(scope)}"
    made = sorted(PopTemplate.objects.filter(pk__in=upload.templates), key=lambda t: upload.templates.index(t.pk))
    data["templates"] = [{"id": t.pk, "name": t.name, "url": _check_url(t.pk, scope)} for t in made]
    data["next"] = _check_url(made[0].pk, scope) if made else ""
    return data


def _check_url(template_id, scope):
    query = urlencode([(name, value) for name, value in scope if value])
    return reverse("pop:template_check", args=[template_id]) + (f"?{query}" if query else "")


def _template_for(request, template_id):
    """A template the user may look at: an enabled one (anyone who generates POPs), or one waiting
    for its trial check or disabled (its uploader, an admin)."""
    template = get_object_or_404(PopTemplate, pk=template_id)
    if template.is_active or _may_disable(request.user, template):
        return template
    raise Http404


def _changeable(request, template_id):
    template = _template_for(request, template_id)
    if not _may_disable(request.user, template):
        raise PermissionDenied
    return template


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_GET
def template_check(request, template_id):
    """The trial page (system design 8.1): one verdict on top, the area to drag on the sample and the
    text and logo steps with quick sketches, the trial pages with their checks and the model's
    view, and confirming or discarding a new template."""
    template = _template_for(request, template_id)
    library.start_previews(template, trial=True)  # templates from before the trial check, or a draw that was cut off
    template.refresh_from_db()
    scope = _scope(request.GET)
    read = library.defaults(template)
    review = template.review or {}
    verdict = library.verdict(template)
    problems = review.get("problems") or []
    pictures = dict(zip(library.PREVIEW_NAMES, [library.preview_picture(template, name) for name in library.PREVIEW_NAMES]))
    trial = []
    for row in template.trial or []:
        name = str(row["page"])
        trial.append({
            **row,
            "picture": _template_picture_url(template, name) if pictures.get(name) else "",
            "problems": [problem for problem in problems if problem.get("page") == row["page"]],
            "sizes_text": " / ".join(str(size) for size in row.get("sizes", [])),
            "case": library.case_name(row["case"]),
            "labels": [str(library.TRIAL_LABELS[key]) for key in row.get("notes", []) if key in library.TRIAL_LABELS],
        })
    return render(request, "pop/check.html", {
        "template": template,
        "scope_query": urlencode([(name, value) for name, value in scope if value]),
        "scope_fields": scope,
        "back": _back(scope, template.slug if template.is_active else ""),
        "can_change": _may_disable(request.user, template),
        "rows": library.describe(template.summary),
        "warnings": template.summary.get("warnings") or [],
        "frame": library.frame(template, read),
        "read": read,
        "verdict": verdict,
        "steps": [("small", _("Small")), ("normal", _("Standard")), ("large", _("Large"))],
        "logo_colors": [("auto", _("Automatic")), ("white", _("White")), ("black", _("Black"))],
        "sample_picture": _template_picture_url(template, "sample") if pictures.get("sample") else "",
        "trial": trial,
        "review": review,
        "busy": verdict["state"] == "checking" or (template.preview_status == "ready" and review.get("status") == "pending"),
        "status_url": reverse("pop:template_check_status", args=[template.pk]),
        "sketch_url": reverse("pop:template_sketch", args=[template.pk, 0]).replace("/0.jpg", "/"),
        "feedback_open": template.feedback.filter(resolved=False).count(),
    })


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_GET
@never_cache
def template_check_status(request, template_id):
    template = _template_for(request, template_id)
    review = template.review or {}
    return JsonResponse({
        "previews": template.preview_status, "review": review.get("status", ""),
        "busy": template.preview_status in ("", "pending") or (template.preview_status == "ready" and review.get("status") == "pending"),
    })


def _number(value):
    if value is None or not str(value).strip():
        return None
    try:
        return float(value)
    except ValueError:
        raise PopError(_("Please fill in a number")) from None


def _settings(source):
    """The trial page's settings as posted or asked for: the area in cm (empty: as measured) and
    the text and logo steps."""
    mode = source.get("logo_color")
    if mode is not None and mode not in logo_contrast.MODES:
        raise PopError(_("Choose Automatic, White or Black for the logo colour."))
    return {
        "top_cm": _number(source.get("top_cm")), "bottom_cm": _number(source.get("bottom_cm")),
        "copy_width_cm": _number(source.get("copy_width_cm")),
        "text": source.get("text") or "normal", "logo": source.get("logo") or "normal",
        "logo_color": mode,
    }


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_POST
def template_adjust(request, template_id):
    """Save the trial page's settings, then check again; or save them and confirm (then=confirm)."""
    template = _changeable(request, template_id)
    scope = _scope(request.POST)
    action = request.POST.get("then")
    confirming = action in ("confirm", "confirm_with_warnings") and template.pending
    try:
        changed = library.set_adjust(template, user=request.user, **_settings(request.POST))
        if not changed and action == "check" and template.preview_status in ("", "pending", "failed"):
            changed = library.start_previews(template, again=template.preview_status == "failed")
        if confirming:
            library.confirm(template, request.user)
    except PopError as exc:
        messages.error(request, str(exc))
    except AuditWriteError:
        messages.error(request, AUDIT_FAILED)
    else:
        if confirming:
            messages.success(request, _("Template “%(name)s” is in use: everyone who makes POPs can choose it") % {"name": template.name})
            return redirect(_back(scope, template.slug))
        if changed and template.is_active:
            messages.success(request, _("Saved: laying out and checking the trial pages again. POPs made from now on use the new settings; generate the ones already made again on POP Generator"))
        elif changed:
            messages.success(request, _("Saved: laying out and checking the trial pages again"))
    return redirect(_check_url(template.pk, scope))


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_POST
def template_fix(request, template_id):
    """帮我改: one step of what the model suggests, then checked again."""
    template = _changeable(request, template_id)
    try:
        library.apply_fix(template, request.POST.get("fix", ""), request.user)
    except PopError as exc:
        messages.error(request, str(exc))
    except AuditWriteError:
        messages.error(request, AUDIT_FAILED)
    else:
        messages.success(request, _("Done (%(fix)s): laying out and checking the trial pages again") % {"fix": library.FIXES[request.POST["fix"]]})
    return redirect(_check_url(template.pk, _scope(request.POST)))


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_POST
def template_feedback(request, template_id):
    """反馈给管理员: a design the trial page can't get right."""
    template = _changeable(request, template_id)
    try:
        library.add_feedback(template, request.POST.get("note", ""), request.user)
    except AuditWriteError:
        messages.error(request, AUDIT_FAILED)
    else:
        messages.success(request, _("Sent to the administrator; the template can still be used or discarded"))
    return redirect(_check_url(template.pk, _scope(request.POST)))


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_GET
def template_sketch(request, template_id, number):
    """A quick picture of trial page `number` with the settings asked for (apps.pop.sketch)."""
    template = _template_for(request, template_id)
    try:
        settings_asked = _settings(request.GET)
    except PopError:
        raise Http404 from None
    adjust = template.layout_adjust
    for key in ("text", "logo", "logo_color"):
        if key not in request.GET:
            continue
        if settings_asked[key] in ("normal", "auto"):
            adjust.pop(key, None)
        else:
            adjust[key] = settings_asked[key]
    auto_area = (template.summary or {}).get("auto_area") or {}
    for key in ("top_cm", "bottom_cm", "copy_width_cm"):
        if key not in request.GET:
            continue
        value = settings_asked[key]
        if value:
            adjust[key] = round(value, 1)
        elif key != "copy_width_cm" and auto_area.get(key):
            adjust[key] = auto_area[key]
        else:
            adjust.pop(key, None)
    try:
        content = sketch.draw(template, number, adjust)
    except LookupError:
        raise Http404 from None
    response = HttpResponse(content, content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"  # an initial fallback sketch may precede the clean raster
    return response


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_POST
def template_review(request, template_id):
    template = _changeable(request, template_id)
    library.start_review(template)
    return redirect(_check_url(template.pk, _scope(request.POST)))


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_POST
def template_confirm(request, template_id):
    template = _changeable(request, template_id)
    scope = _scope(request.POST)
    if not template.pending:
        return redirect(_back(scope, template.slug if template.is_active else ""))
    try:
        library.confirm(template, request.user)
    except PopError as exc:
        return _refuse(request, str(exc), _check_url(template.pk, scope))
    except AuditWriteError:
        messages.error(request, AUDIT_FAILED)
        return redirect(_check_url(template.pk, scope))
    messages.success(request, _("Template “%(name)s” is in use: everyone who makes POPs can choose it") % {"name": template.name})
    return redirect(_back(scope, template.slug))


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_POST
def template_discard(request, template_id):
    template = _changeable(request, template_id)
    scope = _scope(request.POST)
    name = template.name
    try:
        library.discard(template, request.user)
    except PopError as exc:
        messages.error(request, str(exc))
        return redirect(_check_url(template.pk, scope))
    except AuditWriteError:
        messages.error(request, AUDIT_FAILED)
        return redirect(_check_url(template.pk, scope))
    messages.success(request, _("Template “%(name)s” discarded") % {"name": name})
    return redirect(_back(scope, ""))


@login_required
@permission_required("pop.add_poptemplate", raise_exception=True)
@require_GET
def upload_status(request, upload_id):
    upload = get_object_or_404(PopUpload, pk=upload_id)
    if upload.created_by_id != request.user.pk and not request.user.has_perm("pop.change_poptemplate"):
        raise Http404
    if tasks.mark_interrupted(PopUpload.objects.filter(pk=upload.pk)):
        upload.refresh_from_db()
    return JsonResponse(_upload_status(upload, _scope(request.GET)))


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_GET
def template_previews(request, template_id):
    template = _template_for(request, template_id)
    return JsonResponse({
        "status": template.preview_status, "note": template.preview_note,
        "sample": _template_tile(template)["picture"], "pages": _template_pictures(template),
    })


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_GET
def template_picture(request, template_id, name):
    template = _template_for(request, template_id)
    path = library.preview_picture(template, name)
    if name != "sample" and "v" in request.GET and _template_picture_version(template) != request.GET["v"]:
        raise Http404
    if path is None:
        raise Http404
    response = FileResponse(path.open("rb"), content_type="image/jpeg")
    response["Cache-Control"] = "private, max-age=86400"
    return response


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
def template_preview(request, template_id):
    """The template's 8 trial pages, to look at before generating with it. Audited like any download."""
    template = _template_for(request, template_id)
    try:
        content = library.preview(template, request.user)
    except AuditWriteError:
        messages.error(request, AUDIT_FAILED)
        return redirect(_back(_scope(request.GET), template.slug))
    response = HttpResponse(content, content_type=PPTX)
    response["Content-Disposition"] = f'attachment; filename="POP_template_preview_{template.version}.pptx"'
    return response


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_POST
def disable_template(request, template_id):
    """Whoever uploaded a template (or an admin) takes it out of the picker; old decks keep its name."""
    template = get_object_or_404(PopTemplate, pk=template_id, is_active=True)
    if not _may_disable(request.user, template):
        raise PermissionDenied
    try:
        library.set_active(template, False, request.user)
    except AuditWriteError:
        messages.error(request, AUDIT_FAILED)
        return redirect(_back(_scope(request.POST), template.slug))
    messages.success(request, _("Template “%(name)s” is disabled and no longer in the template list") % {"name": template.name})
    return redirect(_back(_scope(request.POST), ""))


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
def template_comparison(request, template_id):
    """Each finished page the template learned from, next to its re-layout. Audited like any download."""
    template = get_object_or_404(PopTemplate, pk=template_id, is_active=True)
    if not template.learned:
        raise Http404
    try:
        content = library.comparison(template, request.user)
    except AuditWriteError:
        messages.error(request, AUDIT_FAILED)
        return redirect(_back(_scope(request.GET), template.slug))
    response = HttpResponse(content, content_type=PPTX)
    response["Content-Disposition"] = f'attachment; filename="POP_template_comparison_{template.version}.pptx"'
    return response


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_POST
def relearn_template(request, template_id):
    """Learn again without the pages ticked as not following the design."""
    template = get_object_or_404(PopTemplate, pk=template_id, is_active=True)
    if not _may_disable(request.user, template):
        raise PermissionDenied
    excluded = [page for page in request.POST.getlist("exclude") if page.isdigit()]
    try:
        library.relearn(template, excluded, request.user)
    except PopError as exc:
        messages.error(request, str(exc))
    except AuditWriteError:
        messages.error(request, AUDIT_FAILED)
    else:
        if template.learned:
            messages.success(request, _("Learned again from pages %(pages)s") % {"pages": _(", ").join(map(str, template.learned["pages"]))})
        else:
            messages.warning(request, _("Fewer than %(min)s finished pages to learn from: the layout now follows the sample page %(page)s only") % {"min": learn.MIN_PAGES, "page": template.page})
    return redirect(_back(_scope(request.POST), template.slug))


def _next(request):
    target = request.POST.get("next", "")
    if url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return target
    return reverse("pop:index")


def _edit_entry(request, source):
    """(period, the store's entry) for Edit POP: a store in the user's villages whose POP the period prints."""
    selection = periods.current_selection(source, request.user)
    if selection.custom:
        raise Http404
    week = selection.start
    lease = source.get("lease", "")
    entries = week_entries(week, Scope(), allowed_villages(request.user), period=selection.period, lease_id=lease)
    entry = next((entry for entry in entries if entry.store.lease_id == lease and entry.included), None)
    if entry is None:
        raise Http404
    return week, entry


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_GET
def edit_sketch(request):
    """Edit POP's live preview: a quick picture of the store's page with the copy being typed, in the chosen
    template (sketch.draw_page: about a second, close to the PPT, not the same fonts)."""
    week, entry = _edit_entry(request, request.GET)
    template = next((option for option in library.available() if option.slug == request.GET.get("template")), None)
    if template is None:
        raise Http404
    if "logo_percent" in request.GET:
        try:
            percent = edits.logo_percent(request.GET["logo_percent"])
        except PopError as exc:
            return HttpResponse(str(exc), status=400)
    else:
        percent = edits.logo_sizes(template, [entry]).get(entry.store.lease_id, 100)
    if request.GET.get("saved") == "1":
        lease = entry.store.lease_id
        copy = edits.edits_for(week, [lease], period=entry.offer.submission.period).get(lease)
        texts = edits.page_texts(entry, copy)
    else:
        texts = request.GET.get("brand", ""), request.GET.get("cn", "")[:2000], request.GET.get("en", "")[:2000]
    picture = edits.draw(template, entry, *texts, logo_percent=percent)
    response = HttpResponse(picture, content_type="image/jpeg")
    response["Cache-Control"] = "no-store"
    return response


@login_required
@permission_required("pop.generate_pop", raise_exception=True)
@require_POST
def edit_save(request):
    """Save copy and/or the page logo together. A logo-only change never writes a copy override."""
    week, entry = _edit_entry(request, request.POST)
    brand = entry.store.brand_name
    try:
        action = request.POST.get("action", "save")
        if action == "remove":
            edits.remove(week, entry, request.user)
            text = _("POP edit removed: %(brand)s prints the offer again") % {"brand": brand}
        else:
            with transaction.atomic():
                if action == "logo" or "logo_percent" in request.POST:
                    template = library.get(request.POST.get("template", ""))
                    percent = edits.logo_percent(request.POST.get("logo_percent"))
                    edits.save_logo(template, entry, request.user, percent)
                if action != "logo":
                    edits.save(week, entry, request.user, brand_name=request.POST.get("brand", ""),
                               text_cn=request.POST.get("cn", ""), text_en=request.POST.get("en", ""))
            text = _("POP edit saved for %(brand)s: generate the POPs again to print it") % {"brand": brand}
    except PopError as exc:
        if _wants_json(request):
            return JsonResponse({"error": str(exc)}, status=400)
        messages.error(request, str(exc))
        return redirect(_next(request))
    except AuditWriteError:
        if _wants_json(request):
            return JsonResponse({"error": str(AUDIT_FAILED)}, status=503)
        messages.error(request, AUDIT_FAILED)
        return redirect(_next(request))
    messages.success(request, text)
    if _wants_json(request):
        return JsonResponse({"ok": True})
    return redirect(_next(request))
