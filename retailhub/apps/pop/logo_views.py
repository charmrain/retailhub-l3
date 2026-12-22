"""品牌 Logo: Retail looks after one logo per brand (system design 5.12, 9). No DWH brand identity or
lease ID on these pages: a brand, the villages its stores are in, and the logo they print with."""

import shutil
import time
import uuid
from pathlib import Path

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.http import FileResponse, Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_GET, require_POST

from apps.accounts.access import allowed_villages
from apps.audit.events import AuditWriteError
from apps.offers.models import Offer, OfferSubmission
from apps.pop import brand_logos
from apps.pop.brand_logos import SCALES, STATUS_LABELS
from apps.pop.logo_import import ADD, KEEP, PICTURES, REPLACE, LogoImportError, import_logos, plan_import
from apps.pop.logos import LogoError, check_image
from apps.stores.scope import Scope, choice
from apps.stores.weeks import parse_week

AUDIT_FAILED = gettext_lazy("The audit record could not be written, so nothing was done. Please try again later")
STATUS_TONES = {"missing": "bad", "lowres": "warn", "suspect": "warn"}
SCALE_CHOICES = [(value, f"{value}%" if value != 100 else gettext_lazy("100% (template default)")) for value in SCALES]
LIST_PARAMS = ("week", "village", "status", "offer", "search")


class LogoUploadForm(forms.Form):
    file = forms.FileField(label=gettext_lazy("Logo picture"),
                           widget=forms.FileInput(attrs={"accept": ".png,.jpg,.jpeg,.webp", "data-file-input": True}),
                           help_text=gettext_lazy("PNG (a transparent background is best), JPG or WebP, the sharper the better: POPs print it in one colour"))
    display_scale = forms.TypedChoiceField(label=gettext_lazy("Display size"), choices=SCALE_CHOICES, coerce=int, initial=100)

    def clean_file(self):
        upload = self.cleaned_data["file"]
        if upload.size > settings.POP_LOGO_MAX_MB * 1024 * 1024:
            raise forms.ValidationError(_("The picture is over %(mb)s MB") % {"mb": settings.POP_LOGO_MAX_MB})
        self.content = upload.read()
        try:
            self.extension = check_image(self.content)
        except LogoError as exc:
            raise forms.ValidationError(str(exc)) from None
        return upload


class ScaleForm(forms.Form):
    display_scale = forms.TypedChoiceField(label=gettext_lazy("Display size"), choices=SCALE_CHOICES, coerce=int)


def _list_query(source):
    return [(name, value) for name in LIST_PARAMS for value in source.getlist(name) if value]


def _list_url(query):
    return f"{reverse('logos:index')}?{urlencode(query)}" if query else reverse("logos:index")


def _brand_url(brand, query):
    return f"{reverse('logos:brand')}?{urlencode([('b', brand.key), *query])}"


def _offer_leases(week):
    active = OfferSubmission.objects.filter(week_start=week, status=OfferSubmission.Status.ACTIVE)
    return set(active.exclude(offer__review_status=Offer.ReviewStatus.NO_OFFER).values_list("lease_id", flat=True))


def _visible(brand, allowed):
    return allowed is None or any(store.village_id in allowed for store in brand.stores)


@login_required
@permission_required("pop.view_brandlogo", raise_exception=True)
@require_GET
def index(request):
    week = parse_week(request.GET.get("week"))
    allowed = allowed_villages(request.user)
    every = brand_logos.brands(villages=allowed, offer_leases=_offer_leases(week))
    villages = sorted({store.village_id for brand in every for store in brand.stores if allowed is None or store.village_id in allowed})
    ticked = tuple(village for village in Scope.from_query(request.GET, allowed).villages if village in villages)
    in_scope = [brand for brand in every if not ticked or any(store.village_id in ticked for store in brand.stores)]
    offer_only = request.GET.get("offer") == "1"
    if offer_only:
        in_scope = [brand for brand in in_scope if brand.has_offer]
    search = request.GET.get("search", "").strip()
    if search:
        in_scope = [brand for brand in in_scope if search.casefold() in brand.name.casefold()]
    status = request.GET.get("status", "")
    if status not in STATUS_LABELS or status == "ok":
        status = ""
    rows = [brand for brand in in_scope if not status or status in brand.statuses]

    query = _list_query(request.GET)
    base = [(name, value) for name, value in query if name != "status"]
    chips = [{"label": _("All brands"), "count": len(in_scope), "tone": "", "active": not status, "query": urlencode(base)}]
    for key in ("missing", "lowres", "suspect"):
        chips.append({
            "label": STATUS_LABELS[key], "count": sum(1 for brand in in_scope if key in brand.statuses),
            "tone": STATUS_TONES[key], "active": status == key,
            "query": urlencode(base if status == key else [*base, ("status", key)]),  # a second click clears it
        })
    return render(request, "pop/logos.html", {
        "week": week,
        "rows": [{"brand": brand, "url": _brand_url(brand, query)} for brand in rows],
        "chips": chips,
        "status_label": STATUS_LABELS.get(status, ""),
        "village_choice": choice("village", ticked, [{"value": v, "villages": "", "hidden": False} for v in villages]),
        "offer_only": offer_only,
        "search": search,
        "filtered": bool(ticked or offer_only or status or search),
        "status_labels": STATUS_LABELS,
        "status_tones": STATUS_TONES,
        "can_change": request.user.has_perm("pop.change_brandlogo"),
        "min_dpi": settings.POP_LOGO_MIN_DPI,
    })


@login_required
@permission_required("pop.view_brandlogo", raise_exception=True)
def brand(request):
    source = request.POST if request.method == "POST" else request.GET
    allowed = allowed_villages(request.user)
    found = brand_logos.brand(source.get("b", ""))
    if found is None or not _visible(found, allowed):
        raise Http404("No such brand")
    query = _list_query(source)
    here = _brand_url(found, query)
    upload_form = LogoUploadForm(initial={"display_scale": found.scale})
    scale_form = ScaleForm(initial={"display_scale": found.scale})

    if request.method == "POST":
        if not request.user.has_perm("pop.change_brandlogo"):
            raise Http404
        action = request.POST.get("action")
        try:
            if action == "upload":
                upload_form = LogoUploadForm(request.POST, request.FILES)
                if upload_form.is_valid():
                    logo = brand_logos.upload(found, upload_form.content, upload_form.extension,
                                              upload_form.cleaned_data["display_scale"])
                    text = _("%(brand)s's logo is updated for %(stores)s") % {"brand": found.name, "stores": _stores_text(found)}
                    if logo.suspect:
                        text += _(". It looks like a solid block: check how it prints")
                    messages.success(request, text)
                    return redirect(here)
            elif action == "scale":
                scale_form = ScaleForm(request.POST)
                if scale_form.is_valid():
                    brand_logos.set_scale(found, scale_form.cleaned_data["display_scale"])
                    messages.success(request, _("%(brand)s's logo display size is now %(scale)s%%") % {"brand": found.name, "scale": scale_form.cleaned_data["display_scale"]})
                    return redirect(here)
        except AuditWriteError:
            messages.error(request, AUDIT_FAILED)
            return redirect(here)

    return render(request, "pop/logo_brand.html", {
        "brand": found,
        "stores": _store_rows(found),
        "stores_text": _stores_text(found),
        "upload_form": upload_form,
        "scale_form": scale_form,
        "query": query,
        "back": _list_url(query),
        "min_dpi": settings.POP_LOGO_MIN_DPI,
        "status_labels": STATUS_LABELS,
        "status_tones": STATUS_TONES,
        "can_change": request.user.has_perm("pop.change_brandlogo"),
    })


def _store_rows(brand):
    rows = []
    for store in sorted(brand.stores, key=lambda s: (str(brand_logos.village_name(s.village_id)), s.is_popup, s.unit_no)):
        rows.append({"name": store.brand_name, "village": brand_logos.village_name(store.village_id), "unit": store.unit_no,
                     "popup": store.is_popup})
    return rows


def _stores_text(brand):
    """"The 3 stores in Shanghai and Suzhou"."""
    villages = _(", ").join(map(str, brand.villages))
    if len(brand.stores) == 1:
        return _("the store in %(villages)s") % {"villages": villages}
    return _("the %(count)s stores in %(villages)s") % {"count": len(brand.stores), "villages": villages}


@login_required
@permission_required("pop.view_brandlogo", raise_exception=True)
@require_GET
def picture(request, digest):
    if not (len(digest) == 64 and all(c in "0123456789abcdef" for c in digest)):
        raise Http404
    path = brand_logos.preview(digest)
    if path is None:
        raise Http404
    response = FileResponse(path.open("rb"), content_type="image/png")
    response["Cache-Control"] = "private, max-age=604800, immutable"  # a new picture has a new digest
    return response


# ---------- Several logos at once (POP Generator's Brand LOGO box, Cassandra's v11 design 6.2) ----------

BATCH_SESSION_KEY = "logo_batch"
HOW = {
    "名称": gettext_lazy("the file name"),
    "去掉 logo、尺寸等字样": gettext_lazy("the file name without “logo”, sizes and such"),
    "英文部分": gettext_lazy("the English part of the name"),
    "中文部分": gettext_lazy("the Chinese part of the name"),
    "别名": gettext_lazy("an alias"),
}
ACTIONS = {REPLACE: gettext_lazy("Replace"), ADD: gettext_lazy("Add"), KEEP: gettext_lazy("Keep the current logo")}


def _batch_dir(token):
    return Path(settings.MEDIA_ROOT) / "pop" / "logo-uploads" / token


def _batch_source(folder):
    """What plan_import reads: the zip, or the folder holding the one picture."""
    zips = sorted(folder.glob("*.zip"))
    return zips[0] if zips else folder


def _clear_old_batches():
    root = Path(settings.MEDIA_ROOT) / "pop" / "logo-uploads"
    if not root.is_dir():
        return
    cutoff = time.time() - 24 * 3600
    for folder in root.iterdir():
        if folder.is_dir() and folder.stat().st_mtime < cutoff:
            shutil.rmtree(folder, ignore_errors=True)


def _batch_plan(request, folder):
    """The import plan for an uploaded batch, brands outside the user's villages left out (named apart)."""
    plan = plan_import(_batch_source(folder))
    allowed = allowed_villages(request.user)
    outside = []
    if allowed is not None:
        mine = {found.key for found in brand_logos.brands(villages=allowed)}
        outside = [match for match in plan.matches if not set(match.keys) & mine]
        plan.matches = [match for match in plan.matches if set(match.keys) & mine]
    return plan, outside


def _reason(match):
    if match.action != KEEP:
        return ""
    if match.suspect:
        return _("In one colour the new file is a solid block (the letters and their background can't be told apart): it can't go on a POP.")
    return _("The new file prints at about %(new)s dpi, the current logo at %(old)s dpi: the current one is sharper.") % {
        "new": match.dpi, "old": match.old_dpi}


def _back_to(request, fallback):
    target = request.POST.get("next", "")
    if url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return target
    return fallback


@login_required
@permission_required("pop.change_brandlogo", raise_exception=True)
@require_POST
def batch(request):
    """Step 1: the uploaded file (one picture, or a zip of pictures named after their brands) matched to
    brands; nothing is saved until Retail confirms (batch_confirm)."""
    upload = request.FILES.get("file")
    back = _back_to(request, reverse("logos:index"))
    if upload is None:
        messages.error(request, _("Choose a file first"))
        return redirect(back)
    if upload.size > settings.POP_LOGO_BATCH_MAX_MB * 1024 * 1024:
        messages.error(request, _("The file is over %(mb)s MB") % {"mb": settings.POP_LOGO_BATCH_MAX_MB})
        return redirect(back)
    name = Path(upload.name).name
    if not name.lower().endswith(tuple(PICTURES) + (".zip",)):
        messages.error(request, _("Upload a PNG, JPG, WebP, SVG or AVIF picture, or a ZIP of them"))
        return redirect(back)
    _clear_old_batches()
    token = uuid.uuid4().hex
    folder = _batch_dir(token)
    folder.mkdir(parents=True)
    with open(folder / name, "wb") as out:
        for chunk in upload.chunks():
            out.write(chunk)
    try:
        plan, outside = _batch_plan(request, folder)
    except (LogoImportError, OSError) as exc:
        shutil.rmtree(folder, ignore_errors=True)
        messages.error(request, _("The file can't be read: %(why)s") % {"why": exc})
        return redirect(back)
    request.session[BATCH_SESSION_KEY] = token
    rows = [{
        "match": match, "action": ACTIONS[match.action], "how": HOW.get(match.how, match.how), "reason": _reason(match),
    } for match in plan.matches]
    return render(request, "pop/logo_batch.html", {
        "token": token, "name": name, "rows": rows, "plan": plan, "outside": outside,
        "taken": sum(1 for match in plan.matches if match.action != KEEP), "back": back,
        "not_matched": len(plan.unmatched) + len(plan.unreadable) + len(outside),
    })


@login_required
@permission_required("pop.change_brandlogo", raise_exception=True)
@require_POST
def batch_confirm(request):
    """Step 2: save the matched logos (not the ones kept) and go back to where the upload started."""
    token = request.POST.get("token", "")
    back = _back_to(request, reverse("logos:index"))
    folder = _batch_dir(token) if len(token) == 32 and token.isalnum() else None
    if folder is None or token != request.session.get(BATCH_SESSION_KEY) or not folder.is_dir():
        messages.error(request, _("This upload has expired: please upload the file again"))
        return redirect(back)
    try:
        plan, _outside = _batch_plan(request, folder)
        import_logos(plan, _batch_source(folder).name)
    except AuditWriteError:
        messages.error(request, AUDIT_FAILED)
        return redirect(back)
    except (LogoImportError, OSError) as exc:
        messages.error(request, _("The file can't be read: %(why)s") % {"why": exc})
        return redirect(back)
    shutil.rmtree(folder, ignore_errors=True)
    request.session.pop(BATCH_SESSION_KEY, None)
    taken = [match.brand for match in plan.matches if match.action != KEEP]
    messages.success(request, _("Logos saved for %(count)s brands: %(brands)s") % {"count": len(taken), "brands": _(", ").join(taken)}
                     if taken else _("No logo was changed"))
    return redirect(back)
