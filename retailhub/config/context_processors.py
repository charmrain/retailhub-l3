"""What every page template gets: the top navigation, the period switcher and the user's villages.

The period and village a user is looking at travel with them between pages, so going from Offer
Overview to Offer Strength Review keeps showing the same period (system design 9).
"""

from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.translation import gettext_lazy as _

from apps.accounts.access import allowed_villages, describe
from apps.stores.weeks import parse_week, period_length, period_name, week_end, week_start
from config.release_notes import RELEASES

# Top navigation (Cassandra's v11 design), in order. `match`: the URL namespaces that mark an entry current.
# POP Generator has its own pages under it: `sub`, where `match` is a view-name prefix and the first entry
# is current when no other is.
NAV = [
    {"name": _("Offer Overview"), "url_name": "offers:review", "match": {"offers"}, "permission": "offers.view_offer"},
    {"name": _("Offer Strength Review"), "url_name": "reports:overview", "match": {"reports"}, "permission": "offers.view_offer"},
    {"name": _("POP Generator"), "url_name": "pop:index", "match": {"pop", "logos"}, "permission": "pop.generate_pop", "sub": [
        {"name": _("Generate"), "url_name": "pop:index", "match": (), "permission": "pop.generate_pop"},
        {"name": _("Brand Logo"), "url_name": "logos:index", "match": ("logos:",), "permission": "pop.view_brandlogo"},
        {"name": _("Upload Template"), "url_name": "pop:template_upload", "match": ("pop:template_", "pop:upload_"),
         "permission": "pop.add_poptemplate"},
    ]},
]
# Query parameters that mean the same thing on every page.
SHARED_PARAMS = ("week", "period", "from", "to", "village")


def allowed_nav(user):
    """The top entries the user may open."""
    return [entry for entry in NAV if user.has_perm(entry["permission"])]


def navigation(request):
    user = getattr(request, "user", None)
    if request.path.startswith("/admin/"):
        return {}
    if user is None or not user.is_authenticated:
        return {"languages": settings.LANGUAGES}  # the sign-in page has the EN / 中文 switch too
    match = getattr(request, "resolver_match", None)
    namespace, view_name = (match.namespace, match.view_name) if match else ("", "")
    # The period and every ticked village go along: the next page shows the same ones (system design 9).
    shared = [(name, value) for name in SHARED_PARAMS for value in dict.fromkeys(v for v in request.GET.getlist(name) if v)]
    query = f"?{urlencode(shared)}" if shared else ""
    nav, sub_nav = [], []
    for entry in allowed_nav(user):
        active = namespace in entry["match"]
        entry_query = query
        if getattr(request, "selected_imported_period", False) and entry["url_name"] == "pop:index":
            # POP accepts a collection period, not an imported historical group.
            villages = [(k, v) for k, v in shared if k == "village"]
            entry_query = f"?{urlencode(villages)}" if villages else ""
        nav.append({"name": entry["name"], "url": reverse(entry["url_name"]) + entry_query, "active": active})
        if active and entry.get("sub"):
            subs = [sub for sub in entry["sub"] if user.has_perm(sub["permission"])]
            current = next((sub for sub in subs if any(view_name.startswith(prefix) for prefix in sub["match"])), subs[0] if subs else None)
            sub_nav = [{"name": sub["name"], "url": reverse(sub["url_name"]) + query, "active": sub is current} for sub in subs]
    allowed = allowed_villages(user)
    works_with_offers = user.has_perm("offers.view_offer") or user.has_perm("pop.generate_pop")
    return {
        "review_environment": getattr(settings, "REVIEW_ENVIRONMENT", False),
        "releases": RELEASES,
        "nav": nav,
        "sub_nav": sub_nav if len(sub_nav) > 1 else [],
        "week_nav": _week_nav(request),
        "my_villages": describe(allowed),
        "no_village": works_with_offers and allowed is not None and not allowed,
        "languages": settings.LANGUAGES,
    }


def _week_nav(request):
    """Links to the previous, next and current week that keep the page's other filters."""
    week = parse_week(request.GET.get("week"))
    this_week = week_start(timezone.localdate())

    def link(day):
        query = request.GET.copy()
        query["week"] = day.isoformat()
        query.pop("job", None)  # a highlighted POP job belongs to the week it was made for
        query.pop("upload", None)  # and a template upload being followed to the page it was started on
        return f"?{query.urlencode()}"

    return {
        "week": week,
        "week_end": week_end(week),
        "label": period_name(week),
        "prev": link(week - period_length()),
        "next": link(week + period_length()),
        "this": link(this_week),
        "this_week": this_week,
        "is_this_week": week == this_week,
        "period_weeks": settings.OFFER_PERIOD_WEEKS,  # for the picker's calendar (apps/stores/weeks.py)
        "anchor": settings.OFFER_PERIOD_ANCHOR,
        # The page's other filters, for the week picker's date form (same rule as link()).
        "keep": [(name, value) for name, values in request.GET.lists() if name not in ("week", "job", "upload") for value in values],
    }
