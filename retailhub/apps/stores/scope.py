"""The Village and RM filters every page shares (system design 9): 本期概览, Offer 校对, Offer
Overview and POP 生成 all follow the same rules.

- Village and RM are lists to tick (templates/includes/multi_select.html); nothing ticked is
  everything. They apply when the list closes.
- RM follows Village: with villages ticked, only the RMs of those villages' stores are offered,
  and an RM ticked before the villages changed is dropped. No filter is ever in effect that the
  page doesn't show as ticked.
- A village the user may not see is never applied. Stores without an RM are 未分配.
- The ticked villages go with the user to the other pages (config/context_processors.py).
"""

from collections import defaultdict
from dataclasses import dataclass

from django.db.models import Q
from django.utils.translation import gettext

from apps.accounts.access import allows

UNASSIGNED_RM = "未分配"
LABELS = {"village": "Village", "rm": "RM"}


def several(query, name):
    """The distinct, non-empty values of ?name=a&name=b, in order."""
    return tuple(dict.fromkeys(value.strip() for value in query.getlist(name) if value.strip()))


def selection_text(values):
    """What a closed list shows (static/js/retailhub.js says the same as ticks change)."""
    if not values:
        return gettext("All")
    return gettext(", ").join(values) if len(values) <= 2 else gettext("%(count)s selected") % {"count": len(values)}


@dataclass(frozen=True)
class Scope:
    villages: tuple = ()
    rms: tuple = ()  # RM names as shown, UNASSIGNED_RM for stores without one

    @classmethod
    def from_query(cls, query, allowed=None):
        return cls(tuple(v for v in several(query, "village") if allows(allowed, v)), several(query, "rm"))

    def __bool__(self):
        return bool(self.villages or self.rms)

    def matches(self, village_id, rm):
        return (not self.villages or village_id in self.villages) and (not self.rms or rm in self.rms)

    def stores(self, stores):
        """A Store queryset narrowed to the ticked villages and RMs."""
        if self.villages:
            stores = stores.filter(village_id__in=self.villages)
        if self.rms:
            named = Q(retail_manager__in=[rm for rm in self.rms if rm != UNASSIGNED_RM])
            stores = stores.filter(named | Q(retail_manager="") if UNASSIGNED_RM in self.rms else named)
        return stores

    def params(self):
        """[(name, value)] for links and hidden fields."""
        return [("village", village) for village in self.villages] + [("rm", rm) for rm in self.rms]


def choices(pairs, scope):
    """(scope, [Village list, RM list]) for the stores a page covers, given as (VillageID, RM) pairs.
    The scope comes back without ticks the lists can't show. Every RM is on the page (hidden when
    its villages aren't ticked), so the RM list can follow a change of villages before it applies."""
    rm_villages = defaultdict(set)
    for village, rm in pairs:
        rm_villages[rm].add(village)
    villages = sorted({village for places in rm_villages.values() for village in places if village})
    ticked = set(scope.villages) & set(villages)
    names = sorted(set(rm_villages) - {UNASSIGNED_RM}) + ([UNASSIGNED_RM] if UNASSIGNED_RM in rm_villages else [])
    rms = [
        {"value": name, "villages": " ".join(sorted(rm_villages[name] - {""})), "hidden": bool(ticked) and not rm_villages[name] & ticked}
        for name in names
    ]
    shown_rms = {option["value"] for option in rms if not option["hidden"]}
    scope = Scope(tuple(v for v in scope.villages if v in villages), tuple(rm for rm in scope.rms if rm in shown_rms))
    return scope, [
        choice("village", scope.villages, [{"value": village, "villages": "", "hidden": False} for village in villages]),
        choice("rm", scope.rms, rms),
    ]


def choice(name, selected, options, label=None):
    """One list for includes/multi_select.html."""
    return {"name": name, "label": label or LABELS[name], "selected": selected, "text": selection_text(selected), "options": options}
