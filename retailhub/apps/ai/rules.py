"""Rule-based YoY judgement (system design 7.3, step 2).

When this year's and last year's offers have the same mechanics and only the
numbers moved, the answer is arithmetic and needs no AI.
"""

COMPARABLE = {"percent_off", "extra_percent_off", "amount_off"}
TYPE_LABELS = {"percent_off": "折扣", "extra_percent_off": "额外折扣", "amount_off": "立减金额"}


def _shape(mechanic):
    """Everything about a mechanic except its number."""
    return (
        mechanic.get("type") or "",
        (mechanic.get("scope") or "").strip().lower(),
        (mechanic.get("condition") or "").strip().lower(),
        bool(mechanic.get("is_up_to")),
        (mechanic.get("unit") or "").strip().upper(),
    )


def _amount(mechanic):
    value = mechanic["value"]
    return f"CNY {value:g}" if (mechanic.get("unit") or "").upper() == "CNY" else f"{value:g}%"


def _label(mechanic):
    label = TYPE_LABELS[mechanic["type"]]
    detail = mechanic.get("condition") or mechanic.get("scope")
    return f"{label}（{detail}）" if detail else label


def compare_by_rules(ty_mechanics, ly_mechanics):
    """("stronger" | "similar" | "weaker", reason) when the rules decide; None when the AI has to judge."""
    if not ty_mechanics or len(ty_mechanics) != len(ly_mechanics):
        return None
    directions, changes = set(), []
    for ty, ly in zip(sorted(ty_mechanics, key=_shape), sorted(ly_mechanics, key=_shape)):
        if _shape(ty) != _shape(ly) or ty.get("type") not in COMPARABLE:
            return None
        if ty.get("value") is None or ly.get("value") is None:
            return None
        if ty["value"] == ly["value"]:
            continue
        direction = "up" if ty["value"] > ly["value"] else "down"
        directions.add(direction)
        verb = "提高到" if direction == "up" else "降到"
        changes.append(f"{_label(ty)}由 {_amount(ly)} {verb} {_amount(ty)}")
    if not directions:
        return "similar", "机制和力度都与对照 Offer 相同"
    if len(directions) > 1:
        return None
    return ("stronger" if directions == {"up"} else "weaker"), "；".join(changes)
