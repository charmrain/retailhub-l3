"""Template-led POP composition, used directly by the normal generator and quick preview.

No engine selector or database setting: keep the template's fonts/colours and choose readable
role targets, independent English sizes and density-dependent spacing instead of maximum fill.
"""
import math
import re
import hashlib
from pathlib import Path
from functools import lru_cache
from dataclasses import dataclass, replace, field

from django.conf import settings

from apps.pop import textfit as tf, structure
from apps.pop.pairs import scope_on_own_line

_SCOPE_CN = re.compile(r'^(精选商品|正价商品|指定商品|部分商品|精选[^，,；;：:（(]*?商品)(.+)$')
_SCOPE_EN = re.compile(r'^(SELECTED ITEMS|REGULAR-PRICED ITEMS|CURRENT SEASON BESTSELLERS|ALL ITEMS)\s+((?:BUY|SPEND)\b.+)$', re.I)


@dataclass
class Composition:
    pairs: list
    fit: tf.Fit
    spec: tf.Spec
    gap_cm: float
    density: int
    candidate_id: str = ""
    score: tuple = ()
    owners: list = field(default_factory=list)
    parallel_keys: list = field(default_factory=list)
    document: object = None
    candidate_count: int = 1
    reasons: list = field(default_factory=list)


def display_pairs(pairs):
    """Display-only shared scope. Split only an exact known bilingual prefix; never infer a scope.

    Return new tuples; the Master Offer and the caller's values are not changed. Unknown or
    bracket-qualified prefixes remain intact instead of losing a condition or a translation.
    """
    pairs = list(pairs)
    document = structure.parse("，".join(c for c, _ in pairs), ", ".join(e for _, e in pairs if e), provided_pairs=pairs)
    return _forms(document)[-1][1]


def _roles(pairs, itemized, from_finished=False):
    levels = tf.roles(pairs)
    if from_finished and itemized:
        return levels  # a repeated finished-page hierarchy is evidence, not an accidental first line
    # Position alone is not a reason to make the first offer larger. A genuinely short standalone
    # headline can keep the template's headline style; a long gift or a whole unpaired paragraph cannot.
    levels = [tf.BODY if r == tf.HERO else r for r in levels]
    offers = [i for i, r in enumerate(levels) if r not in (tf.NOTE, tf.HEADING)]
    if itemized and len(offers) == 1:
        i = offers[0]
        if tf.offer_kind(pairs[i][0]) == 'headline' and len(pairs[i][0].strip()) <= 6:
            levels[i] = tf.HERO
    return levels


def _style(spec, levels):
    if spec.from_finished_pages:
        return replace(spec, body_line_cm=0)
    body = spec.cn_max_pt
    # A one-page template's small body may describe its long sample sentences. Short offers may
    # grow modestly towards the sample's headline, but not to that headline by default.
    if spec.body_line_cm and not spec.single_max_pt and spec.headline_pt > body:
        body = round(min(spec.headline_pt, body * 1.42) / 2) * 2
    body = max(spec.cn_floor_pt, body)
    english = max(spec.en_min_pt, math.ceil(spec.cn_max_pt * spec.en_ratio))
    scope_level = spec.level(tf.HEADING)
    scope_cn = round(body * (scope_level.ratio if tf.HEADING in spec.levels else .8))
    scope_en = max(spec.en_min_pt, math.ceil(scope_cn * scope_level.en_ratio) if tf.HEADING in spec.levels else round(english * .9))
    hero_level = spec.level(tf.HERO)
    # An explicit single-offer sample is the style target, not permission to grow it another 50%.
    hero_cn = spec.single_max_pt or round(spec.headline_pt * 1.2)
    hero_cn = max(body, hero_cn)
    hero_en = english if spec.single_max_pt else max(english, math.ceil(spec.headline_pt * hero_level.en_ratio * 1.2))
    density = sum(r not in (tf.NOTE, tf.HEADING) for r in levels)
    ratio = max(spec.pair_gap_ratio, .65) if density <= 3 else min(spec.pair_gap_ratio, .5)
    return replace(spec, cn_max_pt=body, en_ratio=english / body, body_line_cm=0,
                   pair_gap_ratio=ratio,
                   levels={**spec.levels,
                           tf.HERO: replace(hero_level, ratio=hero_cn / body, en_ratio=hero_en / hero_cn),
                           tf.HEADING: replace(scope_level, ratio=scope_cn / body, en_ratio=scope_en / max(scope_cn, 1))})


def _english(blocks, pairs, width, spec, parallel_keys=None):
    """A long translation can shrink modestly by itself; parallel offers keep the same English size."""
    for block, (_, english) in zip(blocks, pairs):
        if block.role == tf.NOTE or len(block.en_lines) <= 1:
            continue
        floor = max(spec.en_min_pt, math.floor(block.en_pt * .75))
        for size in range(block.en_pt - 1, floor - 1, -1):
            lines = tf.balanced(english, 'latin', size, width, spec.level(block.role).en_bold, spec.level(block.role).en_tracking_pt)
            if len(lines) == 1:
                block.en_pt, block.en_lines = size, lines
                break
    groups = {}
    for i, block in enumerate(blocks):
        kind = tf.offer_kind(block.cn_text)
        if block.role == tf.BODY and kind != 'other':
            key = parallel_keys[i] if parallel_keys is not None else kind
            if key:
                groups.setdefault(key, []).append(i)
    for indices in groups.values():
        size = min(blocks[i].en_pt for i in indices)
        for i in indices:
            blocks[i].en_pt = size
            blocks[i].en_lines = tf.balanced(pairs[i][1], 'latin', size, width, spec.level(tf.BODY).en_bold, spec.level(tf.BODY).en_tracking_pt)




@lru_cache(maxsize=1)
def policy_fingerprint():
    """Invalidate stored trial pictures when layout/writing/validation code changes."""
    names=("pairs.py","structure.py","composition.py","textfit.py","generator.py","layout.py","learn.py","styles.py","render.py","validation.py","library.py","preview.py","logo_contrast.py")
    # The minimum print DPI now affects automatic growth as well as the warning badge.
    digest = hashlib.sha256(str(settings.POP_LOGO_MIN_DPI).encode())
    for name in names:
        digest.update(Path(__file__).with_name(name).read_bytes())
    return digest.hexdigest()

MAX_CANDIDATES = 6


def _forms(document):
    source = ("source", document.pairs, [g.id for g in document.groups],
              [g.parallel_key for g in document.groups], 0, [g.role for g in document.groups])
    if not document.itemized:
        return [source]
    split, owners, parallel, eligible, hints = [], [], [], 0, []
    for group in document.groups:
        if group.scope_pair and group.body_pair and structure.kind(group.body_pair[0]) in ("tier", "bogo", "ordinal", "save", "gift", "spend"):
            split.extend([group.scope_pair, group.body_pair])
            owners.extend([group.id, group.id])
            parallel.extend(["", group.parallel_key])
            hints.extend([tf.HEADING, tf.BODY])
            eligible += 1
        else:
            split.append((group.cn, group.en))
            owners.append(group.id)
            parallel.append(group.parallel_key)
            hints.append(group.role)
    source = (*source[:4], eligible, source[5])
    return [source, ("scoped", split, owners, parallel, 0, hints)] if eligible else [source]


def _identity(pairs, fit, gap):
    return (tuple(pairs), tuple((b.role, b.cn_pt, b.en_pt, tuple(b.cn_lines), tuple(b.en_lines)) for b in fit.blocks), round(gap, 5))


def _score(fit, preferred, missed_scopes, gap, target_gap):
    primary = [b for b in fit.blocks if b.role in (tf.BODY, tf.HERO)]
    severe = sum(max(0., round(.8*preferred.cn_max_pt*preferred.level(b.role).ratio)-b.cn_pt)/max(1,round(preferred.cn_max_pt*preferred.level(b.role).ratio)) for b in primary)
    cn_deficit = sum(max(0., 1 - b.cn_pt / max(1, round(preferred.cn_max_pt * preferred.level(b.role).ratio))) for b in primary)
    en_deficit = sum(max(0., 1 - b.en_pt / max(1, round(preferred.cn_max_pt * preferred.level(b.role).ratio * preferred.level(b.role).en_ratio))) for b in fit.blocks if b.en_lines and b.role != tf.NOTE)
    long = sum(max(0, len(b.cn_lines) - 2) for b in primary)
    long_scope=sum(max(0,len(b.cn_lines)-2) for b in fit.blocks if b.role==tf.HEADING)
    scope_deficit=sum(max(0.,1-b.cn_pt/max(1,round(preferred.cn_max_pt*preferred.level(b.role).ratio))) for b in fit.blocks if b.role==tf.HEADING)
    phrase_breaks=sum(len(b.cn_lines)>1 and (parts:=tf.natural_halves(b.cn_text)) is not None and b.cn_lines!=parts for b in primary)
    lonely = sum(len(b.cn_lines) > 1 and tf._lonely(b.cn_lines[-1], "cn") for b in fit.blocks)
    en_extra = sum(max(0, len(b.en_lines) - 1) for b in fit.blocks)
    return (int(fit.overflow), round(severe, 5), long, missed_scopes, phrase_breaks, round(cn_deficit, 5), long_scope, round(scope_deficit,5), lonely,
            en_extra, round(en_deficit, 5), round(abs(gap-target_gap), 5))


def _rank(plan):
    # Invalid drafts compete by physical excess first, not by how close they stay to a huge font.
    return (int(plan.fit.overflow), plan.fit.height_cm + plan.gap_cm if plan.fit.overflow else 0,
            plan.score, plan.candidate_id)


def candidates(pairs, width_cm, available_height, spec, logo_height, sample_gap, *, itemized=True, document=None):
    normal = _candidates(pairs, width_cm, available_height, spec, logo_height, sample_gap,
                         itemized=itemized, document=document)
    if any(not plan.fit.overflow for plan in normal):
        return normal
    # Only an impossible ordinary layout gets a second spacing pass. Font floors, copy and bounds
    # are unchanged, and already-fitting pages retain their original template-led layout.
    dense = _candidates(pairs, width_cm, available_height, spec, logo_height, sample_gap,
                        itemized=itemized, document=document, dense=True)
    for plan in dense:
        plan.candidate_id = plan.candidate_id.replace(":", ":dense-", 1)
    valid = [plan for plan in dense if not plan.fit.overflow]
    chosen = sorted(valid or normal + dense, key=_rank)[:MAX_CANDIDATES]
    for plan in chosen:
        plan.candidate_count = len(chosen)
    return chosen


def _candidates(pairs, width_cm, available_height, spec, logo_height, sample_gap, *, itemized=True, document=None, dense=False):
    """At most six representative FULL-page plans, then deterministic cross-structure ranking.

    A fixed form may search sizes, but cannot win merely by being enumerated first. Offer ids
    (not rendered scope/note/line counts) control density and comparable-tier harmonisation.
    """
    document = document or structure.parse("，".join(c for c, _ in pairs), ", ".join(e for _, e in pairs if e), provided_pairs=pairs)
    if not itemized:
        document = replace(document, aligned=False, review_copy=())
    forms = _forms(document)
    density = max(1, len(document.offers))
    if not document.itemized:
        density = max(density, 4)
    plans, seen = [], set()
    for name, shown, owners, parallel, missed, role_hints in forms:
        levels = _roles(shown, document.itemized, spec.from_finished_pages)
        levels = [hint if hint in (tf.NOTE,tf.HEADING) else tf.HERO if level==tf.HERO else tf.BODY
                  for hint,level in zip(role_hints,levels)]
        if not document.itemized:
            levels = [tf.BODY] * len(shown)
        preferred = _style(spec, levels)
        if dense:
            preferred = replace(preferred, pair_gap_ratio=min(preferred.pair_gap_ratio, .5),
                                inner_gap_cm=min(preferred.inner_gap_cm, .1))
        em = preferred.cn_max_pt * tf.CM_PER_PT
        multiplier = {1: 1.55, 2: 1.1, 3: .95}.get(density, .8)
        source_multiplier = {1: 1.55, 2: 1.1, 3: .95}.get(max(1, spec.sample_density), .8)
        gap = max(.3, max(sample_gap, em*source_multiplier) * multiplier/source_multiplier)
        if dense:
            gap = max(.3, gap * .5)
        tight = min(gap, max(.3, gap*.8, em*.6))
        minimum = min(preferred.cn_min_pt, preferred.cn_max_pt)
        # The reserve also offers actual rendering a genuinely different point size, not only
        # the same failing text with a different vertical gap.
        policies = [("natural", False, gap, preferred.cn_max_pt),
                    ("compact", True, gap, preferred.cn_max_pt),
                    ("phrased", False, gap, preferred.cn_max_pt),
                    ("reserve", False, tight, max(minimum, preferred.cn_max_pt-2))]
        for flow, shrink, spacing, start in policies:
            height = max(.01, available_height-logo_height-spacing)
            best = None
            for size in dict.fromkeys([*range(start, minimum, -2), minimum]):
                fit = tf._fit_at(shown, levels, size, width_cm, height, preferred, shrink=shrink, parallel_keys=parallel, prefer_phrases=flow=="phrased", shrink_brackets=flow=="compact")
                _english(fit.blocks, shown, width_cm*tf.WIDTH_SLACK, preferred, parallel)
                fit = tf._fit_of(fit.blocks, width_cm*tf.WIDTH_SLACK, height, preferred)
                conserved = all(structure.content_key("".join(p[language] for p in shown)) == structure.content_key(text)
                                for language, text in enumerate((document.text_cn, document.text_en)))
                if not conserved:
                    fit.overflow = True
                candidate_id = f"{name}:{flow}:{size}:{spacing:.5f}"
                score = _score(fit, preferred, missed, spacing, gap)
                plan = Composition(list(shown), fit, preferred, spacing, density, candidate_id, score,
                                   list(owners), list(parallel), document,
                                   reasons=["content-mismatch"] if not conserved else [])
                if best is None or _rank(plan) < _rank(best):
                    best = plan
                if not fit.overflow:
                    break
            key = _identity(best.pairs, best.fit, best.gap_cm)
            if key not in seen:
                seen.add(key)
                plans.append(best)
    plans.sort(key=_rank)
    # Keep complete copy as a diagnostic when impossible, but never call it a valid layout.
    valid = [plan for plan in plans if not plan.fit.overflow]
    pool=valid or plans
    chosen=pool[:MAX_CANDIDATES]
    if not any(p.candidate_id.startswith("source:") for p in chosen) or not any(":reserve:" in p.candidate_id for p in chosen):
        fallback=next((p for p in pool if p.candidate_id.startswith("source:") and ":reserve:" in p.candidate_id),None)
        if fallback is not None and fallback not in chosen:
            chosen[-1]=fallback
            chosen.sort(key=_rank)
    for plan in chosen:
        plan.candidate_count = len(chosen)
    return chosen


def select_candidate(plans):
    return min(plans, key=lambda plan: (plan.score, plan.candidate_id))


def arrange(pairs, width_cm, available_height, spec, logo_height, sample_gap, *, itemized=True, document=None, choice=0):
    plans = candidates(pairs, width_cm, available_height, spec, logo_height, sample_gap,
                       itemized=itemized, document=document)
    return plans[min(max(0, choice), len(plans)-1)]
