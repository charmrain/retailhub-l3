"""Fit POP copy into the template's areas (system design 8.2, step 4).

Lines are broken here with real font metrics instead of being left to PowerPoint, so the
layout is decided once and prints the same everywhere. Chinese is measured with Noto Sans
CJK (the same design as Source Han Sans); English with DejaVu Sans, which runs wider than
BrownStd. Explicit breaks and conservative measurement reduce reflow; final-font rendering is still
checked separately rather than claiming that substitute-font measurement guarantees every print.
"""

import re
from dataclasses import dataclass, field, replace
from functools import lru_cache

from django.conf import settings
from PIL import ImageFont

CM_PER_PT = 2.54 / 72
_SCALE = 4  # measure at 4x the point size for sub-point precision
_CJK = re.compile(r"[　-〿㐀-鿿＀-￯]")
# One token per CJK character or per Latin word / number ("5,500", "70%"). Closing punctuation
# sticks to the token before it, so no line starts with "，" or "）".
_TOKEN = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9.,%'&/+\-]*|[^\sA-Za-z0-9])[，。；：、！？）)]*|\s+")
_BRACKETED = re.compile(r"[（(][^（）()]{1,30}[）)][，。；：、！？]*")  # kept on one line when it fits


_NUMBER_WIDTHS = str.maketrans("０１２３４５６７８９，．％", "0123456789,.%")


def normalize_fact_width(text):
    """One-to-one width normalization for matching facts, never for saving or printing them."""
    return text.translate(_NUMBER_WIDTHS)


# Protected facts/phrases are tokens, not merely penalties checked after a bad break.
_N = r"\d+(?:,\d{3})*(?:\.\d+)?"
_ATOMS = re.compile(
    rf"\d{{1,2}}[:：]\d{{2}}|第\s*(?:{_N}|[一二三四五六七八九十])\s*件(?:半价|折上\s*{_N}\s*折)?|{_N}\s*折?\s*[-–~至到]\s*{_N}\s*折|"
    rf"{_N}\s*%?\s*(?:[-–~]|TO)\s*{_N}\s*%\s*OFF|买\s*{_N}\s*件?\s*得\s*{_N}\s*件|{_N}\s*件(?:折上|享)?\s*{_N}\s*折|"
    rf"低于\s*{_N}\s*折|\bBELOW\s+{_N}\s*%\s+OF\s+THE\s+ORIGINAL\s+PRICE|"
    rf"{_N}\s*(?:元|件|折)|(?:UP\s+TO\s+|GET\s+EXTRA\s+|EXTRA\s+|ADDITIONAL\s+)?{_N}\s*%\s+OFF|"
    rf"(?<![A-Za-z])(?!(?:BUY|SPEND|SAVE|GET|RECEIVE|FOR|EVERY|TO|UP|AT|OFF|JOIN|RMB)\s*\d)[A-Za-z][A-Za-z_-]*\s*\d+(?:\.\d+)?[A-Za-z]*|"
    rf"{_N}\s+RMB|(?:BUY|PURCHASE)\s+{_N}|REGULAR-PRICED\s+ITEMS|SELECTED\s+ITEMS",
    re.I,
)


def protected_breaks(text, lines):
    """Names of semantic atoms crossed by an explicit line break; whitespace is not a fact."""
    compact = lambda value: re.sub(r"\s+", "", value)
    cuts, cursor = [], 0
    for line in lines[:-1]:
        cursor += len(compact(line))
        cuts.append(cursor)
    broken = []
    for match in _ATOMS.finditer(normalize_fact_width(text)):
        token = text[match.start():match.end()]
        start = len(compact(text[:match.start()]))
        end = start + len(compact(token))
        if any(start < cut < end for cut in cuts):
            broken.append(token)
    return broken


HERO, HEADING, BODY, NOTE = "hero", "heading", "body", "note"
LEVEL_NAMES = {HERO: "主标题", HEADING: "小标题", BODY: "正文", NOTE: "备注"}
_DIGIT = re.compile(r"[0-9０-９]")
_NOTE = re.compile(r"^[（(【\[].*[）)】\]]$")
_NOT_TEXT = re.compile(r"[\s，。；：、！？（）()/·\-]")
# Offer kinds (system design 8.2): a headline discount without a condition (全场2折起, 3折起, 低至4折,
# 4折-7折), item tiers (2件折上9折), spend-and-save (满1,000元减100元), spend-and-get (满888元送…),
# spend-for-a-discount (满1,800元折上8折).
_HEADLINE = re.compile(r"折起|低至|^\D*\d+(?:\.\d+)?折$|\d+(?:\.\d+)?折?\s*[-–~至]\s*\d+(?:\.\d+)?折")
_KINDS = (
    ("tier", re.compile(r"\d+\s*件[^，,]*?折|满\s*\d+\s*件")),  # 2件折上9折, 满3件享9折; not a gift's 1件
    ("save", re.compile(r"满.*减|立减")),
    ("gift", re.compile(r"送|赠")),
    ("spend", re.compile(r"满.*折")),
)
_DISCOUNTS = ("headline", "tier", "save", "spend")  # what may be the headline: a membership fee or a gift is not
# A scope line (copy rules R2, R3): 精选商品, 正价商品, 精选5折商品, 精选商品（仅iPhone 15/iPhone 16系列）
_SCOPE_LINE = re.compile(r"^(?:精选商品|正价商品|指定商品|部分商品|精选[^，,；;：:（(\s]*?商品)\s*(?:[（(][^）)]*[）)])?$")


@dataclass(frozen=True)
class Level:
    """One size level of the copy: its Chinese size as a share of the body's, its English size
    as a share of its own Chinese, and whether each is bold."""

    ratio: float
    en_ratio: float
    cn_bold: bool = False
    en_bold: bool = False
    cn_tracking_pt: float | None = None
    en_tracking_pt: float | None = None


@dataclass(frozen=True)
class Spec:
    """How the copy is sized. The first fields come from the template's sample page; the rest
    are Retail's POP rules, the same for every template."""

    cn_max_pt: int  # the body's largest Chinese size
    en_ratio: float  # body English size = body Chinese size x this
    cn_bold: bool = False
    en_bold: bool = False
    levels: dict = field(default_factory=dict)  # HERO / HEADING: Level; a level the sample lacks is the body's
    cn_min_pt: int = 24
    en_min_pt: int = 12
    line_spacing: float = 1.15
    pair_gap_ratio: float = 0.5  # space between two offer items, as a share of the Chinese size
    inner_gap_cm: float = 0.1  # space between an item's Chinese and its English
    brand_max_pt: int = 54  # the brand name standing in for a missing logo
    brand_min_pt: int = 24
    item_shrink: float = 0.8  # one long item may shrink to this share of its level's size to stay on one line
    # A single offer alone on the page grows up to this (0: settings.POP_SINGLE_OFFER_MAX_PT); a
    # template whose pages show a single offer says it itself (layout, learn).
    single_max_pt: int = 0
    # Retail's widest Chinese line on the template's pages, and its widest body line (cm). Copy
    # that grows beyond the sample's sizes (a single offer; short offers on a one-page template)
    # stays within them, so it never runs to the edge of the paper. 0: the copy box's width.
    line_cm: float = 0.0
    body_line_cm: float = 0.0
    cn_tracking_pt: float = 0.0
    en_tracking_pt: float = 0.0
    sample_density: int = 1
    from_finished_pages: bool = False  # several finished pages explicitly demonstrate the hierarchy

    @property
    def cn_floor_pt(self):
        return min(self.cn_min_pt, self.cn_max_pt)

    @property
    def headline_pt(self):
        """The template's headline size: what offer lines may grow to (system design 8.2)."""
        return round(self.cn_max_pt * self.level(HERO).ratio)

    def level(self, name):
        level = self.levels.get(name) or Level(1.0, self.en_ratio, self.cn_bold, self.en_bold)
        return replace(level, cn_tracking_pt=self.cn_tracking_pt if level.cn_tracking_pt is None else level.cn_tracking_pt,
                       en_tracking_pt=self.en_tracking_pt if level.en_tracking_pt is None else level.en_tracking_pt)


@dataclass
class Block:
    cn_lines: list
    en_lines: list
    role: str = BODY
    cn_pt: int = 0
    en_pt: int = 0
    cn_text: str = ""  # the item's Chinese, unbroken


@dataclass
class Fit:
    cn_pt: int  # the body's size (all items when the copy has one level)
    en_pt: int
    blocks: list
    height_cm: float
    overflow: bool  # doesn't fit even at the smallest size; the page is flagged


def is_heading(text):
    """A heading line such as 精选商品 / 会员礼赠 / 以下折扣任选其一: short, with no figures. A
    line in brackets is a note (（数量有限 送完即止）), not a heading: it is laid as body copy."""
    text = text.strip()
    return not _DIGIT.search(text) and not _NOTE.match(text) and len(_NOT_TEXT.sub("", text)) <= 8


def is_note(text):
    """A line in brackets: a condition such as （数量有限，送完即止）, printed as fine print."""
    return bool(_NOTE.match(text.strip()))


def is_scope_line(text):
    """A line that only says which goods (精选商品, 精选5折商品, 精选商品（仅…系列）): a subtitle."""
    return bool(_SCOPE_LINE.match(text.strip()))


def two_offers(text):
    """An item holding two offers (满10,000元减2,000元再送限量礼盒): better as two items."""
    text = text.strip()
    return ("减" in text and bool(re.search(r"送|赠", text))) or len(re.findall(r"\d+\s*件[^，,\d]*?折", text)) >= 2 or text.count("减") >= 2


def offer_kind(text):
    """headline, tier, save, gift or other: what kind of offer a Chinese line is."""
    text = text.strip()
    if _HEADLINE.search(text) and not _KINDS[0][1].search(text):
        return "headline"
    return next((kind for kind, pattern in _KINDS if pattern.search(text)), "other")


def roles(pairs):
    """The level each item takes (system design 8.2): notes in brackets are fine print; headings and
    scope lines (精选商品, 精选5折商品) are subtitles; a single item is the hero (Retail's one-offer
    POPs). With more items, a first discount is the hero (全场2折起 above 2件折上8折) unless it is one
    of a row of parallel offers (2件折上9折 / 3件折上8.5折): those keep one size. A membership fee or a
    gift is never the headline."""
    found = [NOTE if is_note(cn) else HEADING if is_heading(cn) or is_scope_line(cn) else BODY for cn, _ in pairs]
    core = [index for index, role in enumerate(found) if role != NOTE]
    if len(core) == 1:
        found[core[0]] = HERO
        return found
    if found[0] == BODY:
        offers = [pairs[index][0] for index in core[1:] if found[index] == BODY]
        first = offer_kind(pairs[0][0])
        parallel = bool(offers) and first != "headline" and offer_kind(offers[0]) == first
        if first == "headline" or (first in _DISCOUNTS and not parallel):
            found[0] = HERO
    return found


def script_of(text):
    return "cn" if _CJK.search(text) else "latin"


@lru_cache(maxsize=256)
def _font_at(path,index,size_pt):
    return ImageFont.truetype(path,size=round(size_pt*_SCALE),index=index)


def _font(script,size_pt,bold):
    path,index=settings.POP_MEASURE_FONTS[f"{script}_bold" if bold else script]
    return _font_at(str(path),index,size_pt)


_CJK_LATIN = re.compile(r"(?<=[㐀-鿿])(?=[A-Za-z0-9])|(?<=[A-Za-z0-9])(?=[㐀-鿿])")
AUTOSPACE_EM = 0.25  # LibreOffice (the previews) puts a quarter em between Chinese and Latin / figures


def width_cm(text, script, size_pt, bold=False, tracking_pt=0.0):
    """How wide the text prints. Chinese lines count the space the previews put between Chinese and
    figures (精选商品 4 折起): what fits so fits in the preview and in PowerPoint alike."""
    path,index=settings.POP_MEASURE_FONTS[f"{script}_bold" if bold else script]
    return _measured_width(text,script,size_pt,tracking_pt,str(path),index)


@lru_cache(maxsize=65536)
def _measured_width(text,script,size_pt,tracking_pt,path,index):
    # Candidate search repeatedly measures identical prefixes; include the font identity so
    # changing measure-font settings cannot reuse a width from a different font.
    width=_font_at(path,index,size_pt).getlength(text)/_SCALE*CM_PER_PT
    if script=="cn":width+=len(_CJK_LATIN.findall(text))*AUTOSPACE_EM*size_pt*CM_PER_PT
    return max(0.,width+max(0,len(text)-1)*tracking_pt*CM_PER_PT)


def line_height_cm(size_pt, spec):
    return size_pt * spec.line_spacing * CM_PER_PT


def pair_gap_cm(cn_pt, spec):
    """Space between two offer items; it shrinks with the text so long offers still fit."""
    return cn_pt * spec.pair_gap_ratio * CM_PER_PT


def wrap(text, script, size_pt, max_width_cm, bold=False, tracking_pt=0.0):
    """Greedy line breaking on token boundaries. A token wider than the line keeps a line of its own."""
    lines, current = [], ""
    for token in _tokens(text.strip(), script, size_pt, max_width_cm, bold, tracking_pt):
        candidate = current + token
        if current.strip() and width_cm(candidate.rstrip(), script, size_pt, bold, tracking_pt) > max_width_cm:
            lines.append(current.rstrip())
            current = token.lstrip()
        else:
            current = candidate
    if current.strip():
        lines.append(current.rstrip())
    return lines


def _tokens(text, script, size_pt, max_width_cm, bold, tracking_pt=0.0):
    """Merge protected facts and bracket groups before ordinary tokenization."""
    spans = [(m.start(), m.end()) for m in _ATOMS.finditer(normalize_fact_width(text))]
    spans += [(m.start(), m.end()) for m in _BRACKETED.finditer(text)
              if width_cm(m.group(), script, size_pt, bold, tracking_pt) <= max_width_cm]
    spans.sort(key=lambda pair: (pair[0], -pair[1]))
    tokens, cursor = [], 0
    for start, end in spans:
        if start < cursor:
            continue
        while end < len(text) and text[end] in "，。；：、！？）)/":
            end += 1
        tokens.extend(_TOKEN.findall(text[cursor:start]))
        tokens.append(text[start:end])
        cursor = end
    return tokens + _TOKEN.findall(text[cursor:])


def _sizes(maximum, minimum, step=2):
    return [*range(maximum, minimum, -step), minimum]


def block_heights(block, cn_pt=None, en_pt=None, spec=None):
    """(Chinese part, English part) in cm; the English part includes the gap above it."""
    cn_pt, en_pt = cn_pt or block.cn_pt, en_pt or block.en_pt
    cn = len(block.cn_lines) * line_height_cm(cn_pt, spec)
    en = spec.inner_gap_cm + len(block.en_lines) * line_height_cm(en_pt, spec) if block.en_lines else 0.0
    return cn, en


GAP_LIMIT = 1.25  # the space under an item goes by its own size, at most this times the next item's


def gap_base_pt(upper_pt, lower_pt):
    """The size the space between two items goes by: the upper item's, so a hero line gets a little
    more; but no more than GAP_LIMIT x the next item's, or a very big hero (89 pt over 45 pt) leaves a
    hole twice the page's other gaps. Retail's finished pages: 1.3-1.4 cm under a 48-53 pt hero."""
    return min(upper_pt, GAP_LIMIT * lower_pt)


def gap_between(above, below, spec):
    """Space between two offer items (cm)."""
    return pair_gap_cm(gap_base_pt(above.cn_pt, below.cn_pt), spec)


def space_before(blocks, index, spec):
    """Space above blocks[index]: a note sits close under its offer, like the offer's English; the
    next item keeps the space the offer above it calls for."""
    if index == 0:
        return 0.0
    if blocks[index].role == NOTE:
        return spec.inner_gap_cm
    above = next((block for block in reversed(blocks[:index]) if block.role != NOTE), blocks[index - 1])
    return gap_between(above, blocks[index], spec)


def copy_height(blocks, spec):
    return sum(sum(block_heights(block, spec=spec)) for block in blocks) + sum(
        space_before(blocks, index, spec) for index in range(1, len(blocks)))


def fit_pairs(pairs, max_width, max_height, spec):
    """The sizes for the pairs in the area (cm). The body takes the largest Chinese size at which
    everything fits; the hero and heading levels keep their share of it, English follows each
    level's ratio. A long item shrinks on its own (to item_shrink of its level) to stay on one
    line. If a body size not much smaller puts every Chinese item on one line, that one is used:
    a short item broken over two lines ("全场7折" / "起") reads badly."""
    levels = roles(pairs)
    core = [index for index, role in enumerate(levels) if role != NOTE]
    if len(core) == 1 and levels[core[0]] == HERO:
        single = _fit_single(pairs, levels, core[0], max_width, max_height, spec)
        if single is not None:
            return single
    start = spec.cn_max_pt
    if spec.body_line_cm and spec.headline_pt > start:
        start = spec.headline_pt  # short offers may grow, as wide as Retail's body lines go
    best = None
    for body_pt in _sizes(start, min(spec.cn_min_pt, spec.cn_max_pt)):
        fit = _fit_at(pairs, levels, body_pt, max_width, max_height, spec)
        if fit.overflow or (body_pt > spec.cn_max_pt and not _within_retail_widths(fit, spec, body_pt)):
            continue
        if best is None:
            best = fit
        if all(len(block.cn_lines) <= 1 for block in fit.blocks if block.role in (HERO, BODY)):  # subtitles may wrap
            return fit if fit.cn_pt >= ONE_LINE_SHARE * best.cn_pt else best
    return best or _fit_at(pairs, levels, min(spec.cn_min_pt, start), max_width, max_height, spec)


ONE_LINE_SHARE = 0.6  # to keep items on one line, the copy may shrink to this share of the size that fits
# Lines are broken at this share of the box width (the box has no insets): a little room for the
# printing PC's fonts. The space LibreOffice puts between Chinese and figures is measured itself
# (width_cm), so 4% is enough.
WIDTH_SLACK = 0.96


def _fit_at(pairs, levels, body_pt, box_width, max_height, spec, *, shrink=True, parallel_keys=None, prefer_phrases=False, shrink_brackets=True):
    max_width = box_width * WIDTH_SLACK
    blocks = []
    for (cn, en), role in zip(pairs, levels):
        if role == NOTE:
            blocks.append(_note(cn, blocks, body_pt, max_width, spec, english=en))
            continue
        level = spec.level(role)
        role_floor = min(spec.cn_floor_pt, max(1, round(spec.cn_max_pt * level.ratio)))
        cn_pt = max(role_floor, round(body_pt * level.ratio))
        en_pt = max(spec.en_min_pt, round(cn_pt * level.en_ratio))
        cn_pt = _one_line_size(cn,cn_pt,max_width,level.cn_bold,spec,level.cn_tracking_pt) if shrink else cn_pt
        if shrink_brackets:
            cn_pt=_bracket_size(cn,cn_pt,max_width,level.cn_bold,role_floor,level.cn_tracking_pt)
        cn_lines=balanced(cn,"cn",cn_pt,max_width,level.cn_bold,level.cn_tracking_pt)
        if prefer_phrases and role==HEADING and len(cn_lines)>2:
            for point in range(cn_pt-1,role_floor-1,-1):
                wrapped=balanced(cn,"cn",point,max_width,level.cn_bold,level.cn_tracking_pt)
                if len(wrapped)<=2:
                    cn_pt,cn_lines=point,wrapped
                    break
        halves=natural_halves(cn) if prefer_phrases and len(cn_lines)>1 else None
        if halves:
            for point in range(cn_pt, max(role_floor,round(cn_pt*.75))-1,-1):
                if all(width_cm(part,"cn",point,level.cn_bold,level.cn_tracking_pt)<=max_width for part in halves):
                    cn_pt,cn_lines=point,halves
                    break
        blocks.append(Block(
            cn_lines, balanced(en, "latin", en_pt, max_width, level.en_bold, level.en_tracking_pt),
            role, cn_pt, en_pt, cn.strip(),
        ))
    _even_out(blocks, max_width, spec, parallel_keys)
    return _fit_of(blocks, max_width, max_height, spec)


def _bracket_size(text, size_pt, max_width, bold, floor_pt=None, tracking_pt=0.0):
    """The size at which every bracket group of the line fits a line of its own (down to 60%, or to
    the smallest size floor_pt for a bracket that long), so the line breaks before the bracket, not
    inside it: 精选商品 / （仅iPhone 15/iPhone 16系列）."""
    groups = [match.group() for match in _BRACKETED.finditer(text)]
    if not groups:
        return size_pt
    lowest = round(size_pt * 0.6) if floor_pt is None else max(1, min(size_pt, floor_pt))
    for size in range(size_pt, max(1, lowest) - 1, -1):
        if all(width_cm(group, "cn", size, bold, tracking_pt) <= max_width for group in groups):
            return size
    return size_pt


def _note(text, blocks, body_pt, max_width, spec, english=""):
    """Fine print under its offer, at the size of the offer's English."""
    owner = next((block for block in reversed(blocks) if block.role != NOTE), None)
    size = max(spec.en_min_pt, owner.en_pt if owner else round(body_pt * spec.en_ratio))
    return Block(balanced(text, "cn", size, max_width, spec.cn_bold, spec.cn_tracking_pt), balanced(english, "latin", size, max_width, spec.en_bold, spec.en_tracking_pt), NOTE, size, size, text.strip())


def _even_out(blocks, max_width, spec, parallel_keys=None):
    """Parallel offers keep one size: when one of them had to shrink to stay on one line, the
    others of its kind shrink with it (满1,000元减100元 / 满5,000元减800元 / 满10,000元减2,000元…)."""
    groups = {}
    for index, block in enumerate(blocks):
        if block.role == BODY:
            kind = parallel_keys[index] if parallel_keys is not None else offer_kind(block.cn_text)
            if kind and kind != "other":
                groups.setdefault(kind, []).append(block)
    for group in groups.values():
        smallest = min(block.cn_pt for block in group)
        for block in group:
            if block.cn_pt != smallest:
                block.cn_pt = smallest
                block.cn_lines = balanced(block.cn_text, "cn", smallest, max_width, spec.level(BODY).cn_bold, spec.level(BODY).cn_tracking_pt)


def _fit_of(blocks, max_width, max_height, spec):
    too_wide = any(
        any(width_cm(line, "cn", block.cn_pt, spec.level(block.role).cn_bold, spec.level(block.role).cn_tracking_pt) > max_width for line in block.cn_lines)
        or any(width_cm(line, "latin", block.en_pt, spec.level(block.role).en_bold, spec.level(block.role).en_tracking_pt) > max_width for line in block.en_lines)
        for block in blocks
    )
    height = copy_height(blocks, spec)
    body = next((b for b in blocks if b.role == BODY), next((b for b in blocks if b.role != NOTE), blocks[0]))
    illegal = any(
        (block.role != NOTE and block.cn_pt < min(spec.cn_floor_pt, round(spec.cn_max_pt * spec.level(block.role).ratio)))
        or (block.en_lines and block.en_pt < spec.en_min_pt)
        or protected_breaks(block.cn_text or "".join(block.cn_lines), block.cn_lines)
        or protected_breaks(" ".join(block.en_lines), block.en_lines)
        for block in blocks
    )
    return Fit(body.cn_pt, body.en_pt, blocks, height, overflow=bool(too_wide or height > max_height or illegal))


def _within_retail_widths(fit, spec, body_pt):
    """Copy above the sample's sizes: every offer on one line, no line wider than Retail's."""
    for block in fit.blocks:
        limit = spec.body_line_cm if block.role == BODY else spec.line_cm or spec.body_line_cm
        bold = spec.level(block.role).cn_bold
        if block.role == BODY and (len(block.cn_lines) > 1 or block.cn_pt < body_pt):
            return False  # growing: every offer keeps the body size on one line
        if any(width_cm(line, "cn", block.cn_pt, bold, spec.level(block.role).cn_tracking_pt) > limit for line in block.cn_lines):
            return False
    return True


SINGLE_GROWTH = 1.5  # a single offer grows to at most this times the template's headline size
LONG_GAIN = 1.25  # a long single offer takes two lines when that makes it at least this much bigger
# Where a long single offer may break (system design 8.2): 任意消费即送 / 限量帆布袋一个,
# 实付满3,300元 / 赠限量版丝巾…, 满10,000元减2,000元 / 再送限量礼盒.
_NATURAL_BREAKS = (
    re.compile(r"^(.+?即(?:送|赠))(.{2,})$"),
    re.compile(r"^(.+?元)((?:送|赠|立减|减|享|折上).{2,})$"),
    re.compile(r"^(.{2,}?)(再(?:送|赠|享|减|加送).{1,})$"),  # a second offer; not 1件折上再8.5折
    re.compile(r"^(.{4,}?)((?:立减|减|送|赠|享).{3,})$"),  # 精选计价类黄金每克 / 立减140元 (never inside 2件折上9折)
)


def natural_halves(text):
    """The most even two-line break of an offer at a natural point, or None."""
    text = text.strip()
    found = [list(match.groups()) for pattern in _NATURAL_BREAKS if (match := pattern.match(text))]
    return min(found, key=lambda halves: max(len(halves[0]), len(halves[1])), default=None)


def single_cap(spec):
    """How big a single offer may grow: the template's own single offer, or SINGLE_GROWTH x its
    headline, never beyond Retail's largest size (POP_SINGLE_OFFER_MAX_PT) and never below the
    headline."""
    cap = spec.single_max_pt or min(settings.POP_SINGLE_OFFER_MAX_PT, round(SINGLE_GROWTH * spec.headline_pt))
    return max(spec.headline_pt, cap)


def _fit_single(pairs, levels, index, box_width, max_height, spec):
    """One offer alone on the page (system design 8.2): on one line as big as the copy width allows,
    up to the largest size Retail uses for a single offer; a long one (it doesn't fit one line at the
    headline size) in two lines at a natural break, when that makes it at least LONG_GAIN bigger.
    None when neither fits: the general fitting takes over."""
    max_width = min(box_width * WIDTH_SLACK, spec.line_cm or box_width)  # as wide as Retail's lines go
    cn, en = pairs[index]
    level = spec.level(HERO)
    normal = spec.headline_pt
    cap = single_cap(spec)

    def at(lines, size):
        en_pt = max(spec.en_min_pt, round(size * level.en_ratio))
        blocks = [Block(list(lines), balanced(en, "latin", en_pt, max_width, level.en_bold, level.en_tracking_pt), HERO, size, en_pt, cn.strip())]
        for note, _ in pairs[index + 1:]:
            blocks.append(_note(note, blocks, size, max_width, spec))
        fit = _fit_of(blocks, max_width, max_height, spec)
        return None if fit.overflow else fit

    def largest(lines):
        return next((fit for size in _sizes(cap, spec.cn_floor_pt) if (fit := at(lines, size))), None)

    one = largest([cn.strip()])
    halves = natural_halves(cn) if one is None or one.cn_pt < normal else None
    two = largest(halves) if halves else None
    if two and (one is None or two.cn_pt >= LONG_GAIN * one.cn_pt):
        return two
    return one


def _one_line_size(text, size_pt, max_width, bold, spec, tracking_pt=0.0):
    """The item's size, or a little smaller (down to item_shrink of it) if that keeps it on one line."""
    if width_cm(text.strip(), "cn", size_pt, bold, tracking_pt) <= max_width:
        return size_pt
    smallest = max(min(size_pt, spec.cn_floor_pt), round(size_pt * spec.item_shrink))
    for size in range(size_pt - 1, smallest - 1, -1):
        if width_cm(text.strip(), "cn", size, bold, tracking_pt) <= max_width:
            return size
    return size_pt


def balanced(text, script, size_pt, max_width_cm, bold=False, tracking_pt=0.0):
    """Lines as wrap() breaks them, but without one or two Chinese characters, or one English
    word, left alone on the last line: the lines are narrowed until the last one has company
    (same number of lines)."""
    lines = wrap(text, script, size_pt, max_width_cm, bold, tracking_pt)
    if script == "cn" and len(lines) == 2:
        halves = natural_halves(text)
        if halves and all(width_cm(part, script, size_pt, bold, tracking_pt) <= max_width_cm for part in halves):
            return halves  # e.g. 消费满4,500元 / 赠送棒球帽, never split the verb 赠送
    if len(lines) < 2 or not _lonely(lines[-1], script):
        return lines
    width = max_width_cm
    while width > 0.6 * max_width_cm:
        width *= 0.95
        narrower = wrap(text, script, size_pt, width, bold, tracking_pt)
        if len(narrower) != len(lines):
            break
        if not _lonely(narrower[-1], script):
            return narrower
    return lines


def _lonely(line, script):
    return len(line) <= 2 if script == "cn" else " " not in line.strip()


def fit_text(text, box_width_cm, box_height_cm, spec, bold=False):
    """(size, lines): the largest size at which the text fits the box. Used for the brand name stand-in."""
    script = script_of(text)
    for size in _sizes(spec.brand_max_pt, spec.brand_min_pt):
        lines = wrap(text, script, size, box_width_cm, bold)
        fits_height = len(lines) * line_height_cm(size, spec) <= box_height_cm
        if fits_height and all(width_cm(line, script, size, bold) <= box_width_cm for line in lines):
            break
    return size, lines
