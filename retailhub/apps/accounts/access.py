"""Village access for the workbench (system design 9).

allowed_villages() is the one place that decides which villages a user may see:
None means every village, otherwise a (possibly empty) frozenset of VillageIDs.
Pages pass it down to their queries; rows whose village isn't allowed never
leave the server.
"""

from django.conf import settings

from apps.accounts.models import VillageAccess
from apps.stores.models import Store

_CACHE = "_allowed_villages"


def allowed_villages(user):
    """None for every village (superusers, 全部购物村), else the frozenset the user was given."""
    if user is None or not user.is_authenticated:
        return frozenset()
    if user.is_superuser:
        return None
    if not hasattr(user, _CACHE):
        access = VillageAccess.objects.filter(user=user).first()
        if access is None:
            value = frozenset()
        elif access.all_villages:
            value = None
        else:
            value = frozenset(access.villages)
        setattr(user, _CACHE, value)
    return getattr(user, _CACHE)


def allows(allowed, village_id):
    """Whether a row in `village_id` may be shown. Rows with no village (lease not in the store master)
    only show to users who see every village."""
    return allowed is None or (bool(village_id) and village_id in allowed)


def restrict(stores, allowed):
    """A Store queryset limited to the allowed villages."""
    return stores if allowed is None else stores.filter(village_id__in=allowed)


def village_options(allowed):
    """Villages to offer in a page's village filter."""
    if allowed is None:
        return list(Store.objects.order_by("village_id").values_list("village_id", flat=True).distinct())
    return sorted(allowed)


def pick_village(requested, allowed):
    """The village filter to apply: the requested one if the user may see it, else no filter."""
    return requested if requested and allows(allowed, requested) else ""


def village_choices():
    """(VillageID, label) for the admin form: the configured villages plus any the store master has."""
    codes = set(settings.VILLAGES) | set(Store.objects.values_list("village_id", flat=True).distinct())
    return [(code, f"{code} {settings.VILLAGES[code]}" if code in settings.VILLAGES else code) for code in sorted(codes)]


def describe(allowed):
    """For the account menu: 全部购物村 / SHV、SZV / 未分配购物村."""
    if allowed is None:
        return "全部购物村"
    return "、".join(sorted(allowed)) or "未分配购物村"


def can_enter_workbench(user):
    """Use existing page permissions and village scope, never a second directory check."""
    from config.context_processors import allowed_nav

    if not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    from apps.events.views import can_view_calendar

    if not allowed_nav(user) and not can_view_calendar(user):
        return False
    allowed = allowed_villages(user)
    return allowed is None or bool(allowed)
