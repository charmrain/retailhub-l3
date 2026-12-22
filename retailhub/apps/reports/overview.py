"""Offer Strength Review (system design 9, V1 plan 4.4; Cassandra's v11 design 5): every store expected to
submit this period, with its offer, last year's offer and the YoY result, plus the counts for the top."""

import re
from collections import Counter
from dataclasses import asdict, dataclass, replace

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.accounts.access import restrict
from apps.offers.models import LyOffer, Offer, OfferComparison, OfferSubmission
from apps.offers.review import HistoryReviewRow, historical_rows
from apps.stores.models import Store
from apps.stores.scope import UNASSIGNED_RM, Scope, choice
from apps.stores.scope import choices as scope_choices
from apps.stores.weeks import week_end

RESULT_LABELS = {
    "stronger": gettext_lazy("Stronger"),
    "similar": gettext_lazy("Similar"),
    "weaker": gettext_lazy("Weaker"),
    "needs_review": gettext_lazy("Review"),
    "no_ly": gettext_lazy("No Comparable Offer"),
    "missing": gettext_lazy("Not submitted"),
    "no_offer": gettext_lazy("No offer this period"),
    "withdrawn": gettext_lazy("Withdrawn"),
    "processing": gettext_lazy("Waiting for AI"),
    "pending_compare": gettext_lazy("Waiting for comparison"),
    "preview_only": gettext_lazy("Not compared"),
    "select_comparable": gettext_lazy("Select a comparable group"),
}
# Shown as the big counts at the top (v11: Total Brands, Stronger, Similar, Weaker); the others go on one smaller line.
MAIN_RESULTS = ("stronger", "similar", "weaker")
# The brands Total Brands counts: those with an offer this period.
SUBMITTED_RESULTS = ("stronger", "similar", "weaker", "needs_review", "no_ly", "processing", "pending_compare", "select_comparable", "preview_only")
_COMPARED = (Offer.ReviewStatus.PENDING_REVIEW, Offer.ReviewStatus.CONFIRMED)
_FILTER_LABELS = {"village": gettext_lazy("Village"), "rm": gettext_lazy("RM"), "segment": gettext_lazy("Segment"),
                  "result": gettext_lazy("Strength"), "search": gettext_lazy("Brand")}
# Filters that take several values (ticked in a list): a row matches any of them.
MULTI_FILTERS = ("village", "rm", "segment")


@dataclass(frozen=True)
class Filters:
    village: tuple = ()
    rm: tuple = ()
    segment: tuple = ()
    result: str = ""
    search: str = ""

    @classmethod
    def from_query(cls, query):
        """From the page's query string: ?village=SHV&village=SZV&rm=...&segment=...&result=...&search=..."""
        def several(name):
            return tuple(dict.fromkeys(value.strip() for value in query.getlist(name) if value.strip()))

        result = query.get("result", "").strip()
        return cls(
            **{name: several(name) for name in MULTI_FILTERS},
            result=result if result in RESULT_LABELS else "",
            search=query.get("search", "").strip(),
        )

    def as_dict(self):
        return {name: list(value) if name in MULTI_FILTERS else value for name, value in asdict(self).items() if value}

    def describe(self):
        def text(name, value):
            if name == "result":
                return RESULT_LABELS[value]
            return _(", ").join(value) if name in MULTI_FILTERS else value

        parts = [_("%(name)s: %(value)s") % {"name": _FILTER_LABELS[name], "value": text(name, value)} for name, value in self.as_dict().items()]
        return _("; ").join(parts) or _("None")


@dataclass
class OverviewRow:
    lease_id: str
    store: Store | None
    submission: OfferSubmission | None
    offer: Offer | None
    comparison: OfferComparison | None
    comparable_mode: bool = False
    history: LyOffer | None = None  # the imported record the comparison used, if any

    @property
    def brand(self):
        return self.store.brand_name if self.store else self.lease_id

    @property
    def unit_no(self):
        return self.store.unit_no if self.store else ""

    @property
    def village_id(self):
        return self.store.village_id if self.store else ""

    @property
    def rm(self):
        return (self.store.retail_manager if self.store else "") or UNASSIGNED_RM

    @property
    def segment(self):
        return self.store.segment if self.store else ""

    @property
    def _compared_offer(self):
        return self.offer if self.offer and self.offer.review_status in _COMPARED else None

    @property
    def result(self):
        if self.submission is None:
            return "missing"
        if self.submission.status == OfferSubmission.Status.WITHDRAWN:
            return "withdrawn"
        if self.submission.status == OfferSubmission.Status.NO_OFFER or (
            self.offer and self.offer.review_status == Offer.ReviewStatus.NO_OFFER
        ):
            return "no_offer"
        if self._compared_offer and self.comparison:
            return self.comparison.result
        if self.comparable_mode and self._compared_offer:
            return "select_comparable"
        return "processing"

    @property
    def result_label(self):
        return RESULT_LABELS[self.result]

    @property
    def tags(self):
        return self._compared_offer.tags if self._compared_offer else []

    @property
    def edited(self):
        """Retail saved its own copy (Edit on Offer Overview); otherwise the AI's copy counts (v0.43)."""
        return bool(self.offer and self.offer.review_status == Offer.ReviewStatus.CONFIRMED)

    @property
    def has_source(self):
        return self.submission is not None

    @property
    def source_dates(self):
        return self.submission.validity if self.submission else ""

    @property
    def ty_cn(self):
        offer = self._compared_offer
        return (offer.final_text_cn or offer.std_text_cn) if offer else ""

    @property
    def ty_en(self):
        offer = self._compared_offer
        return (offer.final_text_en or offer.std_text_en) if offer else ""

    @property
    def ly_text(self):
        return self.comparison.ly_text if self._compared_offer and self.comparison else ""

    @property
    def ly_period(self):
        """Which dates last year's offer is from: a campaign's own dates (about two weeks), the week, or the month."""
        if self.comparison and hasattr(self.comparison, "period_id"):
            group = self.comparison.period
            dates = self.comparison.reference_dates
            group_dates = f"{group.start_date}–{group.end_date}"
            return str(group) + (" · " + dates if dates and dates.replace("/", "-") != group_dates else "")
        if not self.ly_text:
            return ""
        history = self.history
        if history and history.period_type == LyOffer.PeriodType.RANGE:
            return f"{history.period_name} · {history.period_start:%Y/%m/%d}–{history.period_end:%m/%d}".lstrip(" ·")
        if history and history.period_type == LyOffer.PeriodType.MONTH:
            return _("%(month)s (matched by month)") % {"month": f"{history.period_start:%Y/%m}"}
        start = self.comparison.ly_week_start
        return _("Same period last year, %(start)s–%(end)s") % {"start": f"{start:%Y/%m/%d}", "end": f"{week_end(start):%m/%d}"}

    @property
    def reason(self):
        return reason_text(self.comparison.reason) if self._compared_offer and self.comparison else ""


@dataclass
class ImportedOverviewRow(HistoryReviewRow):
    reference: str = ""
    reference_dates: str = ""
    match_source: str = ""
    offer = submission = comparison = None  # no live Offer or persisted decision for the left side
    edited = False
    has_source = True

    @property
    def lease_id(self):
        if self.store:
            return self.store.lease_id
        return f"import:{self.record.village_id}:{self.record.brand_key}"

    @property
    def unit_no(self):
        return self.store.unit_no if self.store else ""

    @property
    def village_id(self):
        return self.record.village_id

    @property
    def segment(self):
        return self.store.segment if self.store else ""

    @property
    def source_dates(self):
        return f"{self.record.period_start:%Y/%m/%d}–{self.record.period_end:%Y/%m/%d}"

    @property
    def ty_cn(self):
        return self.text_cn or self.record.offer_text

    @property
    def ty_en(self):
        return self.text_en

    @property
    def ly_text(self):
        return self.reference

    @property
    def ly_period(self):
        return self.reference_dates

    @property
    def result(self):
        return {"": "select_comparable", "none": "no_ly", "ambiguous": "needs_review"}.get(
            self.match_source, "preview_only")

    @property
    def result_label(self):
        return RESULT_LABELS[self.result]

    @property
    def reason(self):
        if self.match_source == "ambiguous":
            return _("More than one comparable offer matches this brand.")
        if self.match_source == "same_period":
            return _("Select a different comparable period.")
        if self.match_source == "matched":
            return _("Automatic comparison only runs on submitted offers.")
        return ""


# The two reasons Retail Hub writes itself (apps/offers/comparison.py, stored in Chinese), in the page's
# language. The AI's own reasons stay as it wrote them.
_MANY_LY = re.compile(r"^去年同期有 (\d+) 条不同的 Offer")


def reason_text(reason):
    if reason == "去年同期没有找到这个品牌的 Offer":
        return _("No offer of this brand was found for the same period last year")
    if match := _MANY_LY.match(reason or ""):
        return _("Last year's period has %(count)s different offers: someone needs to choose which to compare with") % {"count": match.group(1)}
    return reason


def week_rows(week, allowed=None):
    """A row per store open that week (design 4.2: a Retail lease whose open and close dates overlap the week),
    in the villages the user may see (`allowed`: None for all). Submissions from other leases are left out
    (offers.review.not_open names them)."""
    stores = {store.lease_id: store for store in restrict(Store.objects.expected_for_week(week), allowed)}
    submissions = {
        submission.lease_id: submission
        for submission in OfferSubmission.objects.filter(week_start=week, lease_id__in=list(stores))
    }
    offers = {
        offer.submission.lease_id: offer
        for offer in Offer.objects.filter(submission__in=submissions.values()).select_related("submission")
    }
    comparisons = {
        comparison.offer_id: comparison
        for comparison in OfferComparison.objects.filter(is_current=True, offer__in=offers.values())
    }
    history = LyOffer.objects.in_bulk([key for comparison in comparisons.values() if (key := _history_id(comparison))])
    rows = []
    for lease_id, store in stores.items():
        offer = offers.get(lease_id)
        comparison = comparisons.get(offer.pk) if offer else None
        rows.append(OverviewRow(
            lease_id=lease_id,
            store=store,
            submission=submissions.get(lease_id),
            offer=offer,
            comparison=comparison,
            history=history.get(_history_id(comparison)),
        ))
    return sorted(rows, key=lambda row: (row.brand.upper(), row.lease_id))


def _history_id(comparison):
    """The ly_offer a comparison used ("ly_offer:12" -> 12), or None."""
    ref = comparison.ly_ref_id if comparison else ""
    return int(ref.removeprefix("ly_offer:")) if ref.startswith("ly_offer:") else None


def apply_filters(rows, filters, *, include_result=True):
    search = filters.search.lower()

    def keep(row):
        return (
            (not filters.village or row.village_id in filters.village)
            and (not filters.rm or row.rm in filters.rm)
            and (not filters.segment or row.segment in filters.segment)
            and (not search or search in row.brand.lower())
            and (not include_result or not filters.result or row.result == filters.result)
        )

    return [row for row in rows if keep(row)]


def summarize(rows):
    counts = Counter(row.result for row in rows)
    return {"expected": len(rows), "total": sum(counts[key] for key in SUBMITTED_RESULTS), **{key: counts[key] for key in RESULT_LABELS}}


def filter_choices(rows, filters):
    """The values each list offers this week, and the filters with any value not on offer dropped:
    Village and RM by the rules every page shares (apps.stores.scope), Segment as well.
    Returns (filters, [{name, label, selected, text, options: [{value, villages, hidden}]}])."""
    scope, lists = scope_choices(((row.village_id, row.rm) for row in rows), Scope(filters.village, filters.rm))
    segments = sorted({row.segment for row in rows if row.segment})
    filters = replace(filters, village=scope.villages, rm=scope.rms, segment=tuple(s for s in filters.segment if s in segments))
    segment = choice("segment", filters.segment, [{"value": value, "villages": "", "hidden": False} for value in segments], "Segment")
    return filters, lists + [segment]


def selection_rows(selection, allowed=None, baseline=None, picks=None):
    from apps.offers.comparable import lookup_many, preview_history_matches
    archive = historical_rows(list(selection.historical_offers(allowed)), allowed)
    imported = [ImportedOverviewRow(row.record, row.store) for row in archive]
    if baseline and imported:
        matches = preview_history_matches(archive, baseline)
        for row in imported:
            if row.record.period_id == baseline.pk:
                row.match_source = "same_period"
            else:
                match = matches[row.record.pk]
                row.match_source = match.source
                row.reference = match.text
                row.reference_dates = match.candidates[0]["dates"] if match.text and match.candidates else ""
    if selection.is_history:
        return sorted(imported, key=lambda row: (row.brand.casefold(), row.village_id, row.record.pk))
    stores = {s.lease_id: s for s in restrict(Store.objects.expected_for_range(selection.start, selection.end), allowed)}
    subs = list(selection.submissions().filter(lease_id__in=stores).select_related("offer", "period").order_by("week_start", "lease_id", "pk"))
    rows = [OverviewRow(sub.lease_id, stores[sub.lease_id], sub, getattr(sub, "offer", None), None,
                        comparable_mode=True) for sub in subs]
    if baseline:
        eligible = [row.offer for row in rows if row._compared_offer and row.submission.status == "active"]
        comparisons = lookup_many(eligible, baseline, stores, picks or {})
        for row in rows:
            if row.offer:
                row.comparison = comparisons.get(row.offer.pk)
    # An arbitrary range has no single collection roster: no invented "not submitted" rows.
    if not selection.custom:
        submitted = {sub.lease_id for sub in subs}
        rows.extend(OverviewRow(lease, store, None, None, None) for lease, store in stores.items() if lease not in submitted)
    return sorted(rows + imported, key=lambda r: (r.brand.casefold(), r.lease_id,
        r.record.period_start if isinstance(r, ImportedOverviewRow) else r.submission.week_start if r.submission else selection.start))
