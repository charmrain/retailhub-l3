"""Comparison against exactly one selected group; GET never calls the AI."""
import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, field
from django.conf import settings
from django.core.exceptions import ValidationError
from apps.ai.compare import compare_offers
from apps.offers.models import ComparableComparison, Offer, LyOffer
from apps.stores.brands import base_brand_key
from apps.stores.models import Store


@dataclass
class Match:
    source: str = "none"
    ref_id: str = ""
    text: str = ""
    mechanics: list = field(default_factory=list)
    candidates: list = field(default_factory=list)


def _store_key(store):
    brand = base_brand_key(store.brand_name) if store.is_popup and settings.POPUP_COMPARE_WITH_MAIN_STORE else store.brand_key
    return store.village_id, brand


def _offer_candidates(group, leases):
    return Offer.objects.filter(
        submission__period=group, submission__lease_id__in=leases,
        submission__status="active", review_status__in=["confirmed", "pending_review"],
    ).select_related("submission__period").order_by("pk")


def _offer_option(offer):
    cn, en = offer.master_cn, offer.master_en
    if not (cn or en):
        return None
    sub = offer.submission
    return {"ref_id": f"offer:{offer.pk}", "text": en or cn, "mechanics": offer.mechanics,
        "lease_id": sub.lease_id, "dates": sub.validity,
        "version": [sub.source_id, sub.source_version, str(sub.updated_at), cn, en]}


def _history_option(history):
    return {"ref_id": f"ly_offer:{history.pk}", "text": history.text, "mechanics": history.mechanics,
        "lease_id": history.lease_id, "dates": f"{history.period_start}–{history.period_end}",
        "version": [history.pk, str(history.imported_at), history.offer_text, history.std_text_en]}


def resolve(offer, group, chosen=""):
    store = Store.objects.filter(lease_id=offer.submission.lease_id).first()
    if not store:
        return Match()
    village, brand = _store_key(store)
    leases = Store.objects.filter(village_id=village, brand_key=brand).values("lease_id")
    options = [option for other in _offer_candidates(group, leases) if (option := _offer_option(other))]
    options.extend(_history_option(h) for h in LyOffer.objects.filter(
        period=group, village_id=village, brand_key=brand,
    ).order_by("pk"))
    return _resolve_options(options, store.lease_id, chosen)


def _resolve_options(options, lease_id, chosen):
    if chosen:
        selected = next((o for o in options if o["ref_id"] == chosen), None)
        if not selected:
            raise ValidationError("所选记录不属于当前对照组或对应店铺/品牌")
        return Match("selected", selected["ref_id"], selected["text"], selected["mechanics"], [selected])
    same = [o for o in options if o["lease_id"] == lease_id]
    options = same or options
    if not options:
        return Match()
    if len({(" ".join(o["text"].lower().split()), json.dumps(o["mechanics"], sort_keys=True)) for o in options}) > 1:
        return Match("ambiguous", candidates=options)
    selected = options[0]
    return Match("matched", selected["ref_id"], selected["text"], selected["mechanics"], options)


def rule_versions():
    from pathlib import Path
    from apps.ai import rules
    files = sorted((Path(settings.BASE_DIR) / "prompts").glob("compar*")) + [Path(rules.__file__)]
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


def context(offer, group, chosen=""):
    return _context(offer, group, chosen, resolve(offer, group, chosen), rule_versions())


def _context(offer, group, chosen, match, versions):
    snapshot = {"current": {"offer": offer.pk, "source": offer.submission.source_id,
        "revision": offer.submission.source_version, "updated_at": str(offer.submission.updated_at),
        "start": str(offer.submission.week_start), "end": str(offer.submission.valid_until),
        "cn": offer.master_cn, "en": offer.master_en, "mechanics": offer.mechanics},
        "group": {"id": group.pk, "key": group.key, "start": str(group.start_date), "end": str(group.end_date)},
        "chosen": chosen, "source": match.source, "ref": match.ref_id, "text": match.text,
        "mechanics": match.mechanics, "members": match.candidates, "model": settings.AI_MODEL,
        "provider": settings.AI_PROVIDER, "endpoint": settings.AI_BASE_URL, "versions": versions}
    digest = hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    return match, digest, snapshot


def lookup(offer, group, chosen=""):
    match, digest, snapshot = context(offer, group, chosen)
    saved = ComparableComparison.objects.filter(offer=offer, period=group, input_hash=digest).first()
    return saved or _unsaved_result(offer, group, match, digest, snapshot)


def _unsaved_result(offer, group, match, digest, snapshot):
    if match.source == "none":
        result, reason = "no_ly", "所选对照组无 Offer"
    elif match.source == "ambiguous":
        result, reason = "needs_review", "所选组内存在多个不同 Offer，请选择用于比较的记录"
    else:
        result, reason = "pending_compare", "待比较：应用对照组后点击比较"
    return ComparableComparison(offer=offer, period=group, input_hash=digest, ref_id=match.ref_id,
        text=match.text, result=result, reason=reason, input_snapshot=snapshot,
        reference_dates=next((c["dates"] for c in match.candidates if c["ref_id"] == match.ref_id), ""), candidates=match.candidates if match.source == "ambiguous" else [])


def _candidate_options(group, keys, *, long_term_only=False):
    """Load scoped candidates once; do not widen a store's match to another village or brand."""
    villages, brands = zip(*keys)
    scope = {"village_id__in": set(villages), "brand_key__in": set(brands)}
    stores = Store.objects.listed().filter(is_popup=False) if long_term_only else Store.objects.all()
    leases = {
        lease: (village, brand)
        for lease, village, brand in stores.filter(**scope).order_by().values_list("lease_id", "village_id", "brand_key")
        if (village, brand) in keys
    }
    options = defaultdict(list)
    for other in _offer_candidates(group, leases):
        if option := _offer_option(other):
            options[leases[other.submission.lease_id]].append(option)
    for h in LyOffer.objects.filter(period=group, **scope).order_by("pk"):
        key = (h.village_id, h.brand_key)
        if key in keys:
            options[key].append(_history_option(h))
    return options


def preview_history_matches(archived, group):
    """Preview exact matches only; saved AI decisions belong to submitted Offers."""
    rows = [row for row in archived if row.record.period_id != group.pk]
    keys = {(row.record.village_id, row.record.brand_key) for row in rows}
    if not keys:
        return {}
    options = _candidate_options(group, keys, long_term_only=True)
    return {row.record.pk: _resolve_options(options.get((row.record.village_id, row.record.brand_key), ()),
                                             row.store.lease_id if row.store else row.record.lease_id or None, "")
            for row in rows}


def lookup_many(offers, group, stores, picks):
    """Report read path: batch candidates and saved results, reusing one request's rule versions."""
    if not offers:
        return {}
    keys_by_lease = {offer.submission.lease_id: _store_key(stores[offer.submission.lease_id]) for offer in offers}
    options = _candidate_options(group, set(keys_by_lease.values()))
    versions = rule_versions()
    pending = {}
    for offer in offers:
        lease = offer.submission.lease_id
        chosen = picks.get(f"pick_{offer.pk}", "")
        match = _resolve_options(options.get(keys_by_lease[lease], ()), lease, chosen)
        match, digest, snapshot = _context(offer, group, chosen, match, versions)
        pending[offer.pk] = _unsaved_result(offer, group, match, digest, snapshot)
    saved = ComparableComparison.objects.filter(
        period=group, offer_id__in=pending,
        input_hash__in=[row.input_hash for row in pending.values()],
    ).select_related("period")
    for row in saved:
        if row.input_hash == pending[row.offer_id].input_hash:
            pending[row.offer_id] = row
    return pending


def refresh(offer, group, chosen="", *, actor=None, run_id=None):
    pending = lookup(offer, group, chosen)
    if pending.pk or pending.result != "pending_compare":
        return pending
    digest, snapshot = pending.input_hash, pending.input_snapshot
    decision = compare_offers(offer.master_en or offer.master_cn, offer.mechanics, pending.text,
        snapshot["mechanics"], object_ref=f"comparable:{offer.pk}:{group.pk}")
    from django.db import transaction
    with transaction.atomic():
        result, _ = ComparableComparison.objects.get_or_create(offer=offer, period=group, input_hash=digest,
            defaults={"ref_id": pending.ref_id, "text": pending.text, "result": decision.result,
                "reason": decision.reason, "ai_model": decision.model, "prompt_version": decision.prompt_version,
                "input_snapshot": snapshot, "reference_dates": pending.reference_dates})
        if actor is not None:
            from apps.audit.events import record_event
            from apps.audit.models import AuditLog
            record_event(AuditLog.Category.CHANGE, "comparable_result", user=actor,
                object_type="comparable_run", object_id=run_id,
                detail={"offer": offer.pk, "period": group.pk, "hash": digest, "result": result.result})
    return result
