"""Which stores of a week get a POP, and why the others don't (system design 8.2)."""

from dataclasses import dataclass

from django.utils.translation import gettext_lazy

from apps.accounts.access import restrict
from apps.offers.models import Offer, OfferSubmission
from apps.stores.models import Store
from apps.stores.scope import Scope

Status = Offer.ReviewStatus


@dataclass
class Entry:
    store: Store
    offer: Offer | None
    reason: str  # why the store gets no POP; empty when it gets one

    @property
    def included(self):
        return not self.reason

    @property
    def reason_label(self):
        return reason_label(self.reason)


def week_entries(week, scope=Scope(), allowed=None, period=None, *, lease_id=None):
    """Every store expected to submit that week in the villages the user may see (and the ticked
    villages and RMs), brands A-Z."""
    stores = scope.stores(restrict(Store.objects.expected_for_range(period.start_date, period.end_date) if period else Store.objects.expected_for_week(week), allowed))
    if lease_id is not None:
        stores = stores.filter(lease_id=lease_id)
    stores = sorted(stores, key=lambda store: (store.brand_name.casefold(), store.unit_no))
    queryset = OfferSubmission.objects.filter(lease_id__in=[store.lease_id for store in stores]).select_related("offer")
    queryset = queryset.filter(period=period) if period else queryset.filter(week_start=week)
    submissions, ambiguous = {}, set()
    for submission in queryset:
        if submission.lease_id in submissions:
            ambiguous.add(submission.lease_id)
        submissions[submission.lease_id] = submission
    entries = []
    for store in stores:
        submission = submissions.get(store.lease_id)
        offer = getattr(submission, "offer", None)
        entries.append(Entry(store, offer, "多个独立 Offer，需明确来源关系" if store.lease_id in ambiguous else _reason(submission, offer)))
    return entries



# Why a store gets no POP. Kept in Chinese as the value (a deck stores them with its skipped stores);
# reason_label gives the page's language.
REASON_LABELS = {
    "多个独立 Offer，需明确来源关系": gettext_lazy("Multiple independent offers: clarify the source relationship"),
    "未填写": gettext_lazy("Not submitted"),
    "已撤回": gettext_lazy("Withdrawn"),
    "本期无 Offer": gettext_lazy("No offer this period"),
    "未校对": gettext_lazy("Not confirmed"),  # decks made before v0.43, when offers waited for a confirm
    "AI 未处理": gettext_lazy("No AI copy yet"),
    "无文案": gettext_lazy("No copy"),
    "不宣传": gettext_lazy("Not to be promoted"),
}


def reason_label(reason):
    return REASON_LABELS.get(reason, reason)


def _reason(submission, offer):
    if submission is None:
        return "未填写"
    if submission.status == OfferSubmission.Status.WITHDRAWN:
        return "已撤回"
    if submission.status == OfferSubmission.Status.NO_OFFER or (offer and offer.review_status == Status.NO_OFFER):
        return "本期无 Offer"
    if offer is None or offer.review_status in (Status.PENDING_PROCESS, Status.AI_FAILED):  # no AI copy yet
        return "AI 未处理"
    if not (offer.master_cn or offer.master_en):
        return "无文案"
    if not offer.promote:
        return "不宣传"
    return ""
