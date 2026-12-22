"""Literal checks for conditions on clearly matched Chinese spend-and-discount offers."""

import re
from collections import defaultdict
from decimal import Decimal

from django.utils.translation import gettext as _

from apps.pop.pairs import outside_brackets
from apps.pop.structure import NUMBER
from apps.pop.textfit import normalize_fact_width

_SPEND_DISCOUNT = re.compile(rf"(?:(折后)\s*)?满\s*({NUMBER})\s*元?\s*(?:再\s*)?折上\s*({NUMBER})\s*折")
# Only a trailing bracketed note or the immediately following standalone phrase belongs to the tier.
_EXCEPTION = re.compile(
    r"\s*[,;；。.]?\s*(?:（\s*特例品除外\s*）|\(\s*特例品除外\s*\)"
    r"|特例品除外(?=\s*(?:[,;；。.]|$)|[^\S\n]*\n))"
)


def _spend_discounts(text):
    text = normalize_fact_width(text)
    items = defaultdict(list)
    for match in outside_brackets(_SPEND_DISCOUNT, text):
        after_discount, amount, rate = match.groups()
        key = Decimal(amount.replace(",", "")), Decimal(rate.replace(",", ""))
        items[key].append((f"满{amount}元折上{rate}折", bool(after_discount), bool(_EXCEPTION.match(text, match.end()))))
    return items


def copy_condition_warnings(source_cn, edited_cn):
    """Check only two explicit conditions; never infer equivalence or match ambiguous tiers."""
    source = _spend_discounts(source_cn)
    if not source:
        return []
    edited = _spend_discounts(edited_cn)
    warnings = []
    for key, originals in source.items():
        candidates = edited.get(key, ())
        if len(originals) != 1 or len(candidates) != 1:
            continue
        offer, after_discount, exception = originals[0]
        kept_basis, kept_exception = candidates[0][1:]
        for phrase, missing in (("折后", after_discount and not kept_basis),
                                ("特例品除外", exception and not kept_exception)):
            if missing:
                warnings.append(_("Chinese copy: check “%(offer)s” — the store wording “%(condition)s” was not found for this offer.")
                                % {"offer": offer, "condition": phrase})
    return warnings
