"""Retail's review of AI-standardized offers (system design 4.5, 9).

From v0.43 nobody confirms the AI's copy: it counts as soon as it is processed
(Offer.master_cn). Retail reads it and opens Edit only to change it; saving stores
Retail's copy as the Master Offer. Every change is written to the audit log in the
same transaction, so no change happens without an audit record.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass

import re

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.accounts.access import allows, restrict
from apps.ai import standardize
from apps.ai.standardize import check_numbers
from apps.audit.events import record_event
from apps.audit.models import AuditLog
from apps.pop.pairs import item_mismatch, mismatch_text, offer_pairs
from apps.offers import copy_trace
from apps.offers.copy_checks import copy_condition_warnings
from apps.offers.models import LyOffer, Offer, OfferSubmission
from apps.stores.models import Store
from apps.stores.scope import UNASSIGNED_RM, Scope

Status = Offer.ReviewStatus
REVIEWABLE = (Status.PENDING_REVIEW, Status.CONFIRMED, Status.NO_OFFER)
# The three counts at the top of Offer Overview (Cassandra's v11 design), each a filter; "all" lists everything.
STATUS_FILTERS = {
    "all": gettext_lazy("All"),
    "submitted": gettext_lazy("Submitted Offers"),
    "need_review": gettext_lazy("Need Review"),
    "missing": gettext_lazy("Not Submitted"),
}
STATUS_LABELS = {
    Status.PENDING_PROCESS: gettext_lazy("Waiting for AI"),
    Status.PENDING_REVIEW: gettext_lazy("AI copy"),
    Status.CONFIRMED: gettext_lazy("Edited"),
    Status.AI_FAILED: gettext_lazy("AI failed"),
    Status.NO_OFFER: gettext_lazy("No offer"),
}
REVIEWED = gettext_lazy("Reviewed")
SUBMISSION_LABELS = {
    OfferSubmission.Status.ACTIVE: gettext_lazy("Submitted"),
    OfferSubmission.Status.NO_OFFER: gettext_lazy("No offer this period"),
    OfferSubmission.Status.WITHDRAWN: gettext_lazy("Withdrawn"),
}
# Listing order after the ones needing review: brands A-Z, the AI's and Retail's copy together.
_ORDER = {Status.PENDING_REVIEW: 1, Status.CONFIRMED: 1, Status.AI_FAILED: 2, Status.PENDING_PROCESS: 3, Status.NO_OFFER: 5}


class ReviewError(Exception):
    """The action doesn't apply to this offer; the message is shown to the user."""


class UpstreamConflict(ReviewError):
    """An action is based on an obsolete source version or a review that no longer exists."""

    def __init__(self):
        super().__init__(_("The upstream offer changed. Review the latest version before saving."))


class CopyPreview:
    @property
    def pairs(self):
        """The copy as the POP lays it out: one Chinese / English pair per item."""
        return offer_pairs(self.text_cn, self.text_en)[0] if self.text_cn or self.text_en else []

    @property
    def mismatch(self):
        return item_mismatch(self.text_cn, self.text_en)


@dataclass
class HistoryReviewRow(CopyPreview):
    record: LyOffer
    store: Store | None

    @property
    def brand(self):
        return self.record.brand_name

    @property
    def rm(self):
        return self.store.rm_display if self.store else UNASSIGNED_RM

    @property
    def text_cn(self):
        return self.record.standardized_copy.get("cn", "")

    @property
    def text_en(self):
        return self.record.standardized_copy.get("en", self.record.std_text_en)

    @property
    def no_offer(self):
        return self.record.standardized_copy.get("is_offer") is False

    @property
    def needs_review(self):
        return bool(self.notices or self.mismatch)

    @property
    def notices(self):
        # A past offer cannot be edited in the current-offer dialog or printed via this screen.
        return [notice_text(flag) for flag in self.record.standardized_copy.get("flags", [])
                if flag.get("code") not in {"not_an_offer", "not_promoted", "items_mismatch"}]

    @property
    def status_label(self):
        if self.record.standardized_copy.get("state") == "failed":
            return STATUS_LABELS[Status.AI_FAILED]
        if self.no_offer:
            return STATUS_LABELS[Status.NO_OFFER]
        if self.text_cn or self.text_en:
            return STATUS_LABELS[Status.PENDING_REVIEW]
        return STATUS_LABELS[Status.PENDING_PROCESS]


def historical_rows(records, allowed):
    """Attach a store only for an unambiguous exact, non-pop-up match during the same offer dates."""
    by_brand = defaultdict(list)
    brands = {row.brand_key for row in records}
    villages = {row.village_id for row in records}
    stores = restrict(Store.objects.listed().filter(is_popup=False, brand_key__in=brands, village_id__in=villages), allowed)
    for store in stores:
        by_brand[store.village_id, store.brand_key].append(store)
    rows = []
    for record in records:
        matches = [s for s in by_brand[record.village_id, record.brand_key]
                   if (s.open_date is None or s.open_date <= record.period_end)
                   and (s.close_date is None or s.close_date >= record.period_start)]
        rows.append(HistoryReviewRow(record, matches[0] if len(matches) == 1 else None))
    return rows


@dataclass
class ReviewRow(CopyPreview):
    offer: Offer
    store: Store | None

    @property
    def copy_baseline(self):
        return copy_trace.baseline(self.offer, self.text_cn, self.text_en)

    @property
    def brand(self):
        return self.store.brand_name if self.store else self.offer.submission.lease_id

    @property
    def rm(self):
        return self.store.rm_display if self.store else UNASSIGNED_RM

    @property
    def flagged(self):
        """The AI left notices and nobody has saved the copy since (saving, changed or not, is the review)."""
        return bool(self.offer.upstream_review) or (self.offer.review_status == Status.PENDING_REVIEW and bool(self.offer.flags))

    @property
    def status_label(self):
        offer = self.offer
        if offer.review_status == Status.CONFIRMED and (offer.final_text_cn, offer.final_text_en) == (offer.std_text_cn, offer.std_text_en):
            return REVIEWED  # saved without a change: someone read the AI's copy
        return STATUS_LABELS.get(offer.review_status, offer.review_status)

    @property
    def submission_label(self):
        return SUBMISSION_LABELS.get(self.offer.submission.status, self.offer.submission.status)

    @property
    def needs_review(self):
        return self.flagged or self.offer.review_status == Status.AI_FAILED

    @property
    def notices(self):
        """The AI's flags to show, except the item count: `mismatch` tells that for the current copy. A
        not-an-offer flag says what to do now, whenever it was saved."""
        if self.offer.review_status != Status.PENDING_REVIEW:
            return []
        return [{**flag, "message": notice_text(flag)} for flag in self.offer.flags if flag.get("code") != "items_mismatch"]

    @property
    def reviewable(self):
        return is_reviewable(self.offer)

    @property
    def text_cn(self):
        if self.offer.review_status == Status.NO_OFFER:
            return ""
        return self.offer.final_text_cn or self.offer.std_text_cn

    @property
    def text_en(self):
        if self.offer.review_status == Status.NO_OFFER:
            return ""
        return self.offer.final_text_en or self.offer.std_text_en


def brand_of(offer):
    return ReviewRow(offer, Store.objects.filter(pk=offer.submission.lease_id).first()).brand


def expected_stores(week, allowed=None, selection=None):
    """The in-scope leases expected to submit, regardless of submission status."""
    stores = Store.objects.expected_for_range(selection.start, selection.end) if selection else Store.objects.expected_for_week(week)
    return restrict(stores, allowed)


def week_rows(week, villages=(), allowed=None, selection=None):
    """Every offer of the week from stores open that week (design 4.2), in the villages the user may see
    (in `villages`, if given), the ones needing Retail first. Offers of other leases: not_open()."""
    stores = expected_stores(week, allowed, selection)
    if villages:
        stores = stores.filter(village_id__in=villages)
    stores = stores.in_bulk()
    offers = Offer.objects.filter(submission__in=selection.submissions(), submission__lease_id__in=list(stores)) if selection else Offer.objects.filter(submission__week_start=week, submission__lease_id__in=list(stores))
    rows = [ReviewRow(offer, stores[offer.submission.lease_id]) for offer in offers.select_related("submission", "reviewed_by")]
    return sorted(rows, key=lambda row: (0 if row.flagged else _ORDER[row.offer.review_status], row.brand.upper()))


def not_open(week, allowed=None, villages=(), selection=None):
    """Submissions of the week from leases not open that week: closed, not Retail, or not in the store master.
    The pages list open stores only; this names the rest, so a submission never goes missing unseen.
    ["Brand（LeaseID）"] in the villages the user may see (and in `villages`, if given)."""
    open_leases = (Store.objects.expected_for_range(selection.start, selection.end) if selection else Store.objects.expected_for_week(week)).values("lease_id")
    submissions = (selection.submissions() if selection else OfferSubmission.objects.filter(week_start=week)).exclude(lease_id__in=open_leases).order_by("lease_id")
    stores = Store.objects.in_bulk([submission.lease_id for submission in submissions])
    names = []
    for submission in submissions:
        store = stores.get(submission.lease_id)
        village = store.village_id if store else ""
        if allows(allowed, village) and (not villages or village in villages):
            names.append(f"{store.brand_name}（{submission.lease_id}）" if store else submission.lease_id)
    return names


def narrow(rows, scope=Scope(), search=""):
    """Rows in the ticked villages and RMs ("未分配" for stores without one) whose brand contains
    `search`, any case."""
    search = search.strip().casefold()
    return [
        row for row in rows
        if scope.matches(row.store.village_id if row.store else "", row.rm) and (not search or search in row.brand.casefold())
    ]


def scope_pairs(rows):
    """(VillageID, RM) of each row, for the shared Village and RM lists."""
    return [(row.store.village_id if row.store else "", row.rm) for row in rows]


# AI notices are stored in Chinese (standardize.review_flags); these read them back in the page's language.
_NOTICE_PATTERNS = {
    "too_long": (re.compile(r"中文 (\d+) 字"), lambda m: standardize.too_long_text(m.group(1))),
    "moved_to_notes": (re.compile(r"已从文案中移出：(.*)$", re.S), lambda m: standardize.moved_text(m.group(1))),
    "number_mismatch": (
        re.compile(r"^(中文|英文)数字和原文对不上：(?:缺少 ([^，；]+))?[，；]?(?:多出 (.+))?$"),
        lambda m: standardize.numbers_text("cn" if m.group(1) == "中文" else "en", m.group(2) or "", m.group(3) or ""),
    ),
    "items_mismatch": (re.compile(r"中文 (\d+) 项、英文 (\d+) 项"), lambda m: mismatch_text(m.group(1), m.group(2))),
}


def notice_text(flag):
    """One AI notice in the page's language. Notices the AI wrote itself (ambiguities) stay as written."""
    code, message = flag.get("code"), flag.get("message", "")
    if code == "not_an_offer":
        return standardize.not_an_offer_text()
    if code == "not_promoted":
        return standardize.not_promoted_text()
    if code == "scope_added":
        return standardize.scope_added_text()
    if code in _NOTICE_PATTERNS:
        pattern, build = _NOTICE_PATTERNS[code]
        if match := pattern.search(message):
            return build(match)
    return message


def filter_rows(rows, status):
    tests = {
        "need_review": lambda row: row.needs_review,
        "missing": lambda row: False,  # the stores that sent nothing are listed instead (week_summary missing)
    }
    test = tests.get(status)
    return [row for row in rows if test(row)] if test else rows


def week_summary(week, scope, rows, search="", allowed=None, selection=None):
    """Counts for the top of the page. `rows` is week_rows() for the same week, narrowed the same way."""
    expected = scope.stores(expected_stores(week, allowed, selection))
    if search.strip():
        expected = expected.filter(brand_name__icontains=search.strip())
    expected = list(expected.order_by("brand_name"))
    selected = selection.submissions() if selection else OfferSubmission.objects.filter(week_start=week)
    filled = set(selected.filter(status__in=[OfferSubmission.Status.ACTIVE, OfferSubmission.Status.NO_OFFER]).values_list("lease_id", flat=True))
    statuses = Counter(row.offer.review_status for row in rows)
    return {
        "expected": len(expected),
        "filled": sum(1 for store in expected if store.lease_id in filled),
        "missing": [] if selection and selection.custom else [store for store in expected if store.lease_id not in filled],
        "flagged": sum(1 for row in rows if row.flagged),
        "need_review": sum(1 for row in rows if row.needs_review),
        "edited": statuses[Status.CONFIRMED],
        "unprocessed": statuses[Status.PENDING_PROCESS] + statuses[Status.AI_FAILED],
        "waiting": statuses[Status.PENDING_PROCESS],
        "no_offer": statuses[Status.NO_OFFER],
        "total": len({r.offer.submission.lease_id for r in rows}),
        "offer_rows": len(rows),
    }


def confirm(offer, user, *, text_cn, text_en, promote, audit_extra=None, revision=None):
    """Save Retail's copy (Edit) as the Master Offer. Returns warnings to show; the copy is saved anyway.
    Saving with no copy at all (TBD, store closed...) is 本期无 Offer: offer.review_status says which.
    The first save is audited as offer_confirm (a person has read the AI's copy), later ones as offer_edit."""
    _check_reviewable(offer)
    revision = revision or copy_trace.revision(offer, user)
    text_cn, text_en = text_cn.strip(), text_en.strip()
    if not text_cn and not text_en:
        mark_no_offer(offer, user, audit_extra=audit_extra, revision=revision)
        return []
    if not text_cn or not text_en:
        raise ReviewError(_("Fill in both Chinese and English, or leave both empty when there is no offer this period"))
    warnings = [
        problem
        for language, text in (("cn", text_cn), ("en", text_en))
        if (problem := check_numbers(offer.submission.offer_text, text, offer.notes, language))
    ]
    if problem := item_mismatch(text_cn, text_en):
        warnings.append(problem)
    details = dict(audit_extra or {})
    if text_cn != offer.master_cn and details.get("upstream_action") != "adopt":
        if conditions := copy_condition_warnings(offer.submission.offer_text, text_cn):
            warnings.extend(conditions)
            details["source_version"] = offer.submission.source_version
    event = "offer_edit" if offer.review_status == Status.CONFIRMED else "offer_confirm"
    before = _snapshot(offer)
    offer.final_text_cn, offer.final_text_en, offer.promote = text_cn, text_en, promote
    _mark_reviewed(offer, Status.CONFIRMED, user)
    edited = (text_cn, text_en) != (offer.std_text_cn, offer.std_text_en)
    _save_and_audit(offer, event, before, {"edited_from_ai": edited, "warnings": warnings, **details}, revision)
    return warnings


def resolve_upstream(offer, user, *, action, version, text_cn="", text_en="", promote=False, revision=None):
    """Resolve only the source version the user reviewed, under the caller's row lock."""
    pending = offer.upstream_review
    if not pending or version != str(pending["version"]):
        raise UpstreamConflict()
    _check_reviewable(offer)
    revision = revision or copy_trace.revision(offer, user)
    details = {"source_version": pending["version"], "upstream_action": action}
    if action == "retry":
        if pending.get("draft_status") != "failed":
            raise ReviewError(_("There is no failed AI draft to retry."))
        pending.update(draft_status="pending", attempts=0, error="")
        _save_and_audit(offer, "offer_source_retry", _snapshot(offer), details, revision)
        return []
    if action == "keep":
        warnings = []
        _save_and_audit(offer, "offer_source_keep", _snapshot(offer), details, revision)
    else:
        if action == "adopt":
            if pending.get("draft_status") != "ready":
                raise ReviewError(_("The latest AI draft is not ready yet."))
            draft = pending["draft"]
            offer.std_text_cn, offer.std_text_en = draft["standardized_cn"], draft["standardized_en"]
            offer.mechanics, offer.tags, offer.flags, offer.notes = (draft[key] for key in ("mechanics", "tags", "flags", "notes"))
            offer.ai_model, offer.prompt_version = draft["model"], draft["prompt_version"]
            text_cn, text_en = (offer.std_text_cn, offer.std_text_en) if draft["is_offer"] else ("", "")
            promote = draft["promote"]
        elif action != "edit":
            raise ReviewError(_("Unknown upstream review action."))
        warnings = confirm(offer, user, text_cn=text_cn, text_en=text_en, promote=promote, audit_extra=details, revision=revision)
    offer.upstream_review = {}
    offer.processed_hash = offer.submission.content_hash  # this version was explicitly reviewed
    offer.save(update_fields=["upstream_review", "processed_hash"])
    return warnings


def mark_no_offer(offer, user, *, audit_extra=None, revision=None):
    """For texts that aren't an offer (TBD, store closed...): the week has no offer. Saving with the
    copy left empty does this."""
    _check_reviewable(offer)
    before = _snapshot(offer)
    revision = revision or copy_trace.revision(offer, user)
    offer.final_text_cn = offer.final_text_en = ""
    _mark_reviewed(offer, Status.NO_OFFER, user)
    _save_and_audit(offer, "offer_mark_no_offer", before, audit_extra or {}, revision)


def is_reviewable(offer):
    """Has the AI's copy or Retail's, or was saved as 本期无 Offer by Retail (it can get copy again). An
    offer the store itself reported as none, or withdrew, stays as the store said."""
    if offer.review_status == Status.NO_OFFER:
        return offer.submission.status == OfferSubmission.Status.ACTIVE
    return offer.review_status in REVIEWABLE


def _check_reviewable(offer):
    if not is_reviewable(offer):
        raise ReviewError(_("This offer is “%(status)s”: it can't be changed")
                          % {"status": STATUS_LABELS.get(offer.review_status, offer.review_status)})


def _snapshot(offer):
    return {
        "review_status": offer.review_status,
        "final_text_cn": offer.final_text_cn,
        "final_text_en": offer.final_text_en,
        "promote": offer.promote,
    }


def _mark_reviewed(offer, status, user):
    offer.review_status = status
    offer.reviewed_by = user
    offer.reviewed_at = timezone.now()


def _save_and_audit(offer, event, before, extra, revision):
    after = _snapshot(offer)
    changes = {key: [before[key], after[key]] for key in after if before[key] != after[key]}
    with transaction.atomic():  # no audit record, no change
        logged = copy_trace.save_revision(offer, revision, event, extra)
        offer.trace_gap = not logged
        extra = {**extra, "copy_event": str(revision.event_id), "trace_gap": not logged}
        offer.save()
        record_event(
            AuditLog.Category.CHANGE, event, object_type="offer", object_id=offer.pk,
            detail={"lease_id": offer.submission.lease_id, "week_start": str(offer.submission.week_start), "changes": changes, **extra},
        )
