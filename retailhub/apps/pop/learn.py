"""Learn a template's layout from finished POPs (system design 8.1).

Retail may upload several finished POPs of one design (the same background) instead of one
sample page: real brands, real offers, one to five items. Each page is read as a sample would
be (apps.pop.layout); across the pages the middle value of each measure is taken, which is
steadier than any single page:

- the logo's visual area, and how wide and tall logos got at most;
- where logo + copy are centred, and how far up and down they went;
- the gap from the logo to the copy, between items, and from an item's Chinese to its English;
- the three size levels as shares of the body.

The body starts from the largest body size of the finished pages and shrinks until the copy fits
(and fits on one line where it can), as on the sample page: Retail's designers make a short offer
big and a long one smaller, so the largest size and the fitting reproduce them better than a
middle size per number of items (system design 17, item 27).

With fewer than MIN_PAGES readable pages there is nothing to learn from: the sample page alone
decides, as before. The result is plain data (JSON), kept with the template.
"""

import hashlib
import math
import statistics
from dataclasses import replace

from pptx.enum.shapes import MSO_SHAPE_TYPE

from apps.pop import layout
from apps.pop.errors import PopError
from apps.pop.textfit import BODY, CM_PER_PT, HEADING, HERO, Level, line_height_cm, wrap

MIN_PAGES = 3
CAP_MARGIN = 1.15  # learned logo limits: the largest seen, plus this much
PAIR_GAP_RANGE, INNER_GAP_RANGE = (0.1, 1.5), (0.0, 0.6)  # what measured spacing may be (share of size / cm)


def design_groups(prs):
    """[[page, ...], ...]: the file's pages by design (the same background), in page order."""
    groups = {}
    for number, slide in enumerate(prs.slides, start=1):
        groups.setdefault(_design(prs, slide), []).append(number)
    return list(groups.values())


def group_of(prs, page):
    return next(group for group in design_groups(prs) if page in group)


def _design(prs, slide):
    """What makes two pages the same design: their full-page pictures, or the layout they take
    their background from when they have none."""
    page_area = prs.slide_width * prs.slide_height
    pictures = []
    for shape in slide.shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.PICTURE and shape.width * shape.height >= 0.5 * page_area:
            try:
                pictures.append(hashlib.sha256(shape.image.blob).hexdigest())
            except Exception:  # a linked picture: its name stands in
                pictures.append(shape.name)
    return "|".join(sorted(pictures)) or f"layout:{slide.slide_layout.part.partname}"


def readings(prs, pages, excluded=()):
    """Each page's reading (a layout.Sample), for the pages that can be read."""
    found = []
    for number in pages:
        if number in excluded:
            continue
        try:
            found.append(layout.inspect(prs, number))
        except PopError:
            continue
    return found


def learn(prs, pages, excluded=()):
    """What the finished pages have in common, or None with fewer than MIN_PAGES of them."""
    read = readings(prs, pages, excluded)
    if len(read) < MIN_PAGES:
        return None
    base = read[0]
    area = statistics.median(r.logo.area_cm2 for r in read)
    root = math.sqrt(area)
    max_width = min(base.copy_width, max(max(r.logo.visible.width for r in read) * CAP_MARGIN, root))
    max_height = max(max(r.logo.visible.height for r in read) * CAP_MARGIN, root)
    tops = [r.logo.visible.top for r in read]
    bottoms = [2 * r.centre_y - r.logo.visible.top for r in read]
    levels = {BODY: {"en_ratio": statistics.median(r.spec.en_ratio for r in read)}}
    # The hero: every page that could have one counts (several items, a first one with figures),
    # those whose first item is no bigger as 1: one page with a big first line isn't the design.
    could = [r for r in read if len(r.items) > 1 and not r.items[0].heading]
    hero_ratio = statistics.median(r.spec.levels[HERO].ratio if HERO in r.spec.levels else 1.0 for r in could) if could else 1.0
    heroes = [r.spec.levels[HERO] for r in read if HERO in r.spec.levels]
    levels[HERO] = (
        {"ratio": hero_ratio, "en_ratio": statistics.median(level.en_ratio for level in heroes)}
        if heroes and hero_ratio >= 1.05 else None
    )
    headings = [r.spec.levels[HEADING] for r in read if HEADING in r.spec.levels]
    levels[HEADING] = (
        {"ratio": statistics.median(level.ratio for level in headings), "en_ratio": statistics.median(level.en_ratio for level in headings)}
        if headings else None
    )
    gaps, inners = [], []
    for r in read:
        page_gaps, page_inners = _spacing(r)
        gaps += page_gaps
        inners += page_inners
    learned = {
        "pages": [r.page for r in read],
        "logo": {"area_cm2": round(area, 2), "max": [round(max_width, 2), round(max_height, 2)]},
        "centre_y_cm": round(statistics.median(r.centre_y for r in read), 2),
        "limits": [round(min(statistics.median(r.top_limit for r in read), min(tops)), 2),
                   round(max(statistics.median(r.bottom_limit for r in read), max(bottoms)), 2)],
        "gap_cm": round(statistics.median(r.gap_cm for r in read), 2),
        "levels": levels,
        "body_pt": round(max(r.cn.size_pt for r in read), 1),
        "single_pt": max((r.spec.single_max_pt for r in read), default=0),  # pages with a single offer: its size
        "line_cm": max(r.spec.line_cm for r in read),  # Retail's widest line on the finished pages
    }
    if len(gaps) >= 2:
        learned["pair_gap_ratio"] = round(_clamp(statistics.median(gaps), PAIR_GAP_RANGE), 2)
    if len(inners) >= 2:
        learned["inner_gap_cm"] = round(_clamp(statistics.median(inners), INNER_GAP_RANGE), 2)
    return learned


def apply(sample, learned):
    """The sample page with the learned layout in place of what it shows on its own."""
    logo = replace(sample.logo, area_cm2=learned["logo"]["area_cm2"], max_width=learned["logo"]["max"][0],
                   max_height=learned["logo"]["max"][1])
    levels = {}
    for name in (HERO, HEADING):
        value = learned["levels"].get(name)
        if value:
            cn, en = sample.level_texts(name)  # the look stays the base page's
            levels[name] = Level(value["ratio"], value["en_ratio"], cn.bold, en.bold, cn.tracking_pt, en.tracking_pt)
    spec = replace(
        sample.spec, cn_max_pt=round(_body_pt(learned, sample)), en_ratio=learned["levels"][BODY]["en_ratio"], levels=levels,
        single_max_pt=learned.get("single_pt") or sample.spec.single_max_pt,
        # Finished pages show Retail's sizes for short offers too: they don't grow (body_line_cm 0).
        line_cm=learned.get("line_cm") or sample.spec.line_cm, body_line_cm=0.0, from_finished_pages=True,
        pair_gap_ratio=learned.get("pair_gap_ratio", sample.spec.pair_gap_ratio),
        inner_gap_cm=learned.get("inner_gap_cm", sample.spec.inner_gap_cm),
    )
    top, bottom = learned["limits"]
    return replace(sample, logo=logo, spec=spec, centre_y=learned["centre_y_cm"], top_limit=top,
                   bottom_limit=bottom, gap_cm=learned["gap_cm"])


def _body_pt(learned, sample):
    """The body size to start from. Templates learned before 2026-11-06 kept a size per number of
    items: the largest of them."""
    if "body_pt" in learned:
        return learned["body_pt"]
    return max((pt for _, pt in learned.get("body_by_count", [])), default=sample.spec.cn_max_pt)


def _spacing(sample):
    """([gap between items, as a share of the size it goes by (textfit.gap_base_pt)], [Chinese-to-English
    gaps in cm]) measured where items, or an item's two languages, sit in boxes of their own."""
    boxes = dict(layout._shapes(sample.slide.shapes._spTree, layout._identity, layout._inherited_frames(sample.slide)))
    spec, gaps, inners = sample.spec, [], []
    for item, after in zip(sample.items, sample.items[1:]):
        cn_box, next_box = boxes.get(item.cn.shape), boxes.get(after.cn.shape)
        if cn_box is None or next_box is None or item.cn.shape is after.cn.shape:
            continue
        cn_height = _lines(item.cn, cn_box.width) * line_height_cm(item.cn.size_pt, spec)
        height = cn_height
        if item.en is not None:
            en_box = boxes.get(item.en.shape)
            en_height = _lines(item.en, (en_box or cn_box).width) * line_height_cm(item.en.size_pt, spec)
            if item.en.shape is not item.cn.shape and en_box is not None:
                inners.append(en_box.top - cn_box.top - cn_height)
                height = en_box.top - cn_box.top + en_height
            else:
                height += spec.inner_gap_cm + en_height
        gaps.append((next_box.top - cn_box.top - height) / (gap_base_pt(item.cn.size_pt, after.cn.size_pt) * CM_PER_PT))
    return gaps, inners


def _lines(sample_text, width_cm):
    text = layout._paragraph_text(sample_text.paragraph).strip()
    script = "cn" if layout._CJK.search(text) else "latin"
    return max(1, len(wrap(text, script, sample_text.size_pt, max(width_cm, 1.0), sample_text.bold, sample_text.tracking_pt)))


def _clamp(value, bounds):
    low, high = bounds
    return min(max(value, low), high)
