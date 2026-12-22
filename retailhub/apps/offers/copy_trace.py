"""Trace the actual Offer, never infer an edit from the latest model response."""

import logging
import re

from django.core import signing
from django.db import DatabaseError, transaction
from django.utils.translation import gettext_lazy as _

from apps.ai.models import StandardizationEvent
from apps.ai.tracing import record
from apps.stores.models import Store

CATEGORIES = {
    "term": _("Fixed terminology"),
    "expression": _("Translation or wording"),
    "structure": _("Grouping or order"),
    "number": _("Numbers or units"),
    "scope": _("Offer conditions"),
    "store": _("Store correction"),
    "layout": _("Layout only"),
    "other": _("Other reason"),
}
SALT = "offers.review.copy.v1"
logger = logging.getLogger(__name__)
# This only routes feedback. It does not change the standardizer's warnings or the saved text.
# Keep the two languages independent: a correct translation on one side cannot
# hide a removed condition on the other. Synonyms denote the same business scope.
SCOPES = {
    "nonmember": r"非会员|\bNON[- ]?MEMBERS?\b",
    "new_member": r"新会员|新入会|\bNEW MEMBERS?\b",
    "member": r"会员|入会|\bMEMBERS?(?:HIP)?\b",
    "vip": r"\bVIPS?\b|贵宾",
    "footwear": r"鞋履|鞋类|鞋款|鞋子|鞋|\b(?:FOOTWEAR|SHOES?|SNEAKERS?)\b",
    "apparel": r"服饰|服装|衣服|成衣|\b(?:APPAREL|CLOTHING|GARMENTS?)\b",
    "bags": r"箱包|包袋|手袋|背包|\b(?:BAGS?|HANDBAGS?|LUGGAGE)\b",
    "accessories": r"配饰|配件|\bACCESSOR(?:Y|IES)\b",
    "kids": r"儿童|童装|\b(?:KIDS?|CHILDREN)\b",
    "men": r"男装|男士|\bMEN\b",
    "women": r"女装|女士|\bWOMEN\b",
}
FACT = re.compile(
    "|".join(f"(?P<{key}>{pattern})" for key, pattern in SCOPES.items())
    + r"|\d+(?:[,.]\d+)*|[一二两三四五六七八九十百千]+|除外|不含|仅限|限量|任选|每满|折后|折上|低至|折起|全场|不叠加|EXTRA|EXCEPT|EXCLUDING|ONLY|UP TO|EVERY|\bOR\b",
    re.I,
)


def facts(copy):
    return [[m.lastgroup or m.group() for m in FACT.finditer(copy[k].upper())] for k in ("cn", "en")]


def possible_fact_change(payload):
    """Recheck pre-fix records without rewriting their original evidence."""
    before, after = payload.get("before"), payload.get("after")
    if not all(
        isinstance(c, dict) and all(isinstance(c.get(k), str) for k in ("cn", "en")) for c in (before, after)
    ):
        return True
    return facts(before) != facts(after)


def copy_of(offer):
    return {"cn": offer.master_cn, "en": offer.master_en, "promote": offer.promote}


def baseline(offer, cn, en):
    return signing.dumps(
        {
            "offer": offer.pk,
            "source": offer.submission.source_version,
            "event": str(offer.copy_event_id or ""),
            "copy": {"cn": cn, "en": en, "promote": offer.promote},
        },
        salt=SALT,
        compress=True,
    )


def source_event(offer, origin, *, kind="run", **details):
    sub = offer.submission
    store = Store.objects.filter(pk=sub.lease_id).values("brand_name", "village_id").first() or {}
    return StandardizationEvent(
        kind=kind,
        origin=origin,
        offer_id=offer.pk,
        submission_id=sub.pk,
        source_version=sub.source_version,
        source_id=sub.source_id,
        lease_id=sub.lease_id,
        brand=store.get("brand_name", sub.lease_id),
        village_id=store.get("village_id", ""),
        period_id=sub.period_id,
        content_hash=sub.content_hash,
        prior_event_id=offer.copy_event_id,
        payload={
            "original": sub.offer_text,
            "status": sub.status,
            "from": str(sub.week_start),
            "until": str(sub.valid_until or ""),
            "before": copy_of(offer),
            **details,
        },
    )


def revision(offer, user, form=None):
    form = form or {}
    opened, evidence = None, "unknown"
    try:
        ref = signing.loads(form.get("copy_baseline", ""), salt=SALT)
        if ref["offer"] == offer.pk and ref["source"] == offer.submission.source_version:
            opened = ref["copy"]
            evidence = (
                "verified"
                if opened == copy_of(offer) and ref["event"] == str(offer.copy_event_id or "")
                else "concurrent"
            )
    except signing.BadSignature:
        pass  # A legacy or untrusted baseline cannot become a learning sample.
    pending = offer.upstream_review
    draft = pending.get("draft") or {}
    event = source_event(
        offer,
        "overview",
        kind="review",
        actor_id=user.pk,
        opened=opened,
        evidence=evidence,
        note=form.get("edit_note", "").strip(),
        source_before=pending.get("before"),
        review_version=pending.get("version"),
        draft=draft or None,
    )
    event.draft_run_id = draft.get("run_id")
    if form.get("edit_category") in CATEGORIES:
        event.category = form["edit_category"]
    return event


def save_revision(offer, event, action, extra):
    before, after = event.payload["before"], copy_of(offer)
    changed = [key for key in after if before[key] != after[key]]
    text_changed = any(key in changed for key in ("cn", "en"))
    upstream = extra.get("upstream_action")
    event.payload.update(after=after, changed=changed, action=action, warnings=extra.get("warnings", []))
    if upstream:
        outcome = "source_" + upstream
    elif not after["cn"]:
        outcome = "no_offer"
    elif not before["cn"]:
        outcome = "restored"
    elif not text_changed:
        outcome = "promote" if changed else "unchanged"
    else:
        outcome = "edited"
    # A source pointer is evidence only when the frozen text agrees. In particular a
    # keep decision after a source change must not assign the old AI to the new source.
    if text_changed and not upstream and not event.prior_event_id and event.payload["evidence"] == "verified":
        event.payload["evidence"] = "unlinked"
    if text_changed and not upstream and event.prior_event_id:
        try:
            with transaction.atomic():
                prior = StandardizationEvent.objects.filter(
                    event_id=event.prior_event_id, offer_id=offer.pk
                ).first()
        except DatabaseError:
            logger.exception("trace_gap prior=%s offer=%s", event.prior_event_id, offer.pk)
            prior = None
        if prior and all(prior.payload.get("after", {}).get(k) == before[k] for k in ("cn", "en")):
            event.prompt_version, event.bundle_id = prior.prompt_version, prior.bundle_id
            if prior.content_hash != event.content_hash:
                event.payload["evidence"] = "source_changed"
        else:
            event.payload["evidence"] = "unknown"
    event.payload["possible_fact_change"] = possible_fact_change(event.payload)
    if outcome == "edited" and (after["cn"], after["en"]) == (offer.std_text_cn, offer.std_text_en):
        event.payload["reverted"] = True
    event.eligible = (
        outcome == "edited"
        and event.payload["evidence"] == "verified"
        and not event.payload["possible_fact_change"]
        and not event.payload.get("reverted")
        and event.category not in ("store", "layout", "number", "scope")
    )
    ok = record(event, outcome)
    if upstream == "adopt":
        offer.copy_event_id = event.draft_run_id if after["cn"] else None
    elif text_changed or not after["cn"]:
        offer.copy_event_id = event.event_id if ok and after["cn"] else None
    return ok
