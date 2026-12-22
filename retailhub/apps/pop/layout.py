"""Read a POP template's sample page (system design 8.1).

Retail designs the POP in PowerPoint as usual: one page with the background, a sample brand
logo and sample offer copy. Nothing has to be renamed: the copy is the text that reads like an
offer (折, 满, 减, OFF, SPEND ...), the logo is the picture centred just above it. Naming a shape
LOGO or 文案 in the Selection Pane overrides what is found, for pages the rules get wrong.

From that page the generator takes:
- the logo's reference size: its visible area before fitting each page's copy and mark,
  and its colour (PowerPoint's brightness -100% / +100%,
  or the picture's own colour);
- where logo + copy sit: their centre line on the sample, which every page keeps, and how far
  they may reach up and down without running into the page's other content;
- the copy's look: the topmost Chinese paragraph gives the Chinese font, colour, boldness and
  largest size, the topmost English paragraph the English ones.
Everything else on the page (background, titles, decoration) is kept on every generated slide.
"""

import io
import math
import re
import warnings
from dataclasses import dataclass, field, replace

from PIL import Image
from pptx import Presentation
from pptx.oxml.ns import qn

from apps.pop import styles
from apps.pop.errors import PopError
from apps.pop.logos import MAX_PIXELS, full_mask, visible_box
from apps.pop.textfit import BODY, CM_PER_PT, HEADING, HERO, Level, Spec, is_heading, line_height_cm, width_cm, wrap

LOGO_NAMES = {"logo"}
COPY_NAMES = {"文案", "copy"}
SHAPE_TAGS = {qn("p:sp"), qn("p:pic"), qn("p:grpSp"), qn("p:graphicFrame"), qn("p:cxnSp")}
EMU_PER_CM = 360000
SVG_BLIP = "{http://schemas.microsoft.com/office/drawing/2016/SVG/main}svgBlip"
MIN_GAP_CM = 0.3  # logo and copy never touch, whatever the sample shows
MIN_COPY_WIDTH_CM, MIN_ROOM_CM = 4.0, 6.0
SIDE_MARGIN_CM = 2.0  # found (not named) copy keeps at least this far from the page's sides
TOP_MARGIN_CM, BOTTOM_MARGIN_CM = 2.5, 1.0
FOUND_COPY_LOWEST = 0.82  # found copy may reach down to this share of the page height
CLEARANCE_CM = 0.3  # from the page's other content
RECTANGLE_AREA_SHARE = 0.5  # a LOGO rectangle is the most a logo may take; the base logo is half of it
MIN_COPY_PT = 14  # smaller text is terms and conditions, not offer copy
_CJK = re.compile(r"[㐀-鿿]")
_LATIN = re.compile(r"[A-Za-z]")
_FIGURES = re.compile(r"^[0-9０-９.,%]+$")  # a big figure in a text box of its own, over a gap in a line
_GAP = re.compile(r"[ 　]{2,}|　+")
DEFAULT_TEXT_PT = 18.0  # PowerPoint's, when the deck doesn't set one
_OFFER = re.compile(r"折|满|减|送|赠|元|立享|特惠|优惠|%|OFF\b|SAVE\b|SPEND\b|RMB|¥|BUY\b|GET\b|FREE\b", re.IGNORECASE)
HOW_TO_NAME = "在 PowerPoint 的「开始 → 选择 → 选择窗格」里，把示例 Logo 命名为 LOGO、放示例文案的文本框（或组合）命名为 文案，再上传"


@dataclass(frozen=True)
class Box:
    """A shape's frame on the slide, in cm."""

    left: float
    top: float
    width: float
    height: float

    @property
    def right(self):
        return self.left + self.width

    @property
    def bottom(self):
        return self.top + self.height

    @property
    def center_x(self):
        return self.left + self.width / 2

    @property
    def area(self):
        return self.width * self.height

    def overlaps_columns(self, left, right):
        return self.left < right and self.right > left

    def rounded(self):
        return [round(value, 2) for value in (self.left, self.top, self.width, self.height)]


@dataclass(frozen=True)
class SampleText:
    """The sample paragraph whose look the generated copy takes over."""

    shape: object  # p:sp element holding the paragraph
    paragraph: object  # a:p
    run: object  # a:r
    size_pt: float
    bold: bool
    font: str
    color: str

    @property
    def tracking_pt(self):
        return int(self.run.find(qn("a:rPr")).get("spc", "0")) / 100

    @property
    def alignment(self):
        return self.paragraph.find(qn("a:pPr")).get("algn", "l")

    def describe(self):
        return {"font": self.font, "size_pt": self.size_pt, "bold": self.bold, "color": self.color}


@dataclass(frozen=True)
class SampleLogo:
    element: object  # the sample logo picture, or a LOGO rectangle
    name: str
    picture: bool
    visible: Box  # the logo's visible part on the sample page (a picture's frame minus its blank margin)
    area_cm2: float  # visual reference before page-specific sizing
    max_width: float
    max_height: float
    color: str  # hex, what every logo is turned into
    color_source: str

    def describe(self):
        return {
            "name": self.name, "kind": "图片" if self.picture else "矩形", "visible": self.visible.rounded(),
            "area_cm2": round(self.area_cm2, 1), "max": [round(self.max_width, 2), round(self.max_height, 2)],
            "color": self.color, "color_source": self.color_source,
        }


@dataclass
class Sample:
    slide: object  # python-pptx Slide
    page: int  # 1-based, as Retail counts pages
    found: bool  # True: logo and copy were found by the rules; False: both were named
    logo: SampleLogo
    copy: list  # the elements holding the sample copy; with the logo, left out of every slide
    column_x: float  # logo and copy are centred on this vertical line
    copy_width: float
    top_limit: float  # logo + copy stay between these two
    bottom_limit: float
    centre_y: float  # logo + copy are centred on this line, as on the sample
    gap_cm: float  # between the logo's bottom and the first line of copy
    cn: SampleText  # the body level's
    en: SampleText
    spec: Spec
    page_height: float
    warnings: list = field(default_factory=list)
    texts: dict = field(default_factory=dict)  # level -> (Chinese SampleText, English SampleText) for the levels it has
    items: list = field(default_factory=list)  # the sample copy as SampleItems, in reading order
    logo_png: bytes | None = None  # the sample logo as a picture (None for vector art and rectangles)
    page_width: float = 0.0

    @property
    def dropped(self):
        return [self.logo.element, *self.copy]

    def level_texts(self, level):
        """(Chinese, English) sample paragraphs whose look a level's lines take: the body's when
        the sample has no such level."""
        return self.texts.get(level) or (self.cn, self.en)

    def describe_levels(self):
        found = {}
        for level in (HERO, HEADING, BODY):
            if level not in self.texts:
                found[level] = None
                continue
            cn, en = self.texts[level]
            found[level] = {
                "cn_pt": cn.size_pt, "en_pt": en.size_pt if en else None,
                "ratio": round(self.spec.level(level).ratio, 2), "sample": _paragraph_text(cn.paragraph).strip()[:16],
            }
        return found

    def summary(self):
        """What was read, for the admin page and the template record."""
        return {
            "page": self.page,
            "found": self.found,
            "logo": self.logo.describe(),
            "column_x": round(self.column_x, 2),
            "copy_width": round(self.copy_width, 2),
            "limits": [round(self.top_limit, 2), round(self.bottom_limit, 2)],
            "centre": round(self.centre_y / self.page_height, 3),
            "page_size": [round(self.page_width, 2), round(self.page_height, 2)],
            "line_cm": self.spec.line_cm,
            "gap_cm": round(self.gap_cm, 2),
            "cn": self.cn.describe(),
            "en": self.en.describe(),
            "levels": self.describe_levels(),
            "warnings": self.warnings,
        }


def read(path, page=None):
    """The sample page of the template file at `path`. Raises PopError saying what to fix."""
    return inspect(open_presentation(path), page)


def open_presentation(path):
    try:
        return Presentation(path)
    except Exception:  # python-pptx raises several kinds for files that aren't pptx
        raise PopError("文件打不开：请上传 PowerPoint 的 .pptx 文件") from None


def inspect(prs, page=None):
    """The sample page: page `page` (1-based), or the first page that works."""
    slides = list(prs.slides)
    if page is not None:
        if not 1 <= page <= len(slides):
            raise PopError(f"模板只有 {len(slides)} 页，没有第 {page} 页")
        return _sample(prs, slides[page - 1], page)
    problems = []
    for number, slide in enumerate(slides, start=1):
        try:
            return _sample(prs, slide, number)
        except PopError as exc:
            problems.append(str(exc))
    raise PopError(problems[0] if problems else "模板里没有页面")


def survey(prs):
    """[(page, problem or "")] for every page: which pages can be a template."""
    pages = []
    for number, slide in enumerate(prs.slides, start=1):
        try:
            _sample(prs, slide, number)
            pages.append((number, ""))
        except PopError as exc:
            pages.append((number, str(exc)))
    return pages


def _sample(prs, slide, page):
    page_w, page_h = prs.slide_width / EMU_PER_CM, prs.slide_height / EMU_PER_CM
    boxes = dict(_shapes(slide.shapes._spTree, _identity, _inherited_frames(slide)))
    named = _named(boxes)
    warnings = [
        f"有 {len(named[key])} 个命名为 {label} 的元素，用的是最上面的一个"
        for key, label in (("logo", "LOGO"), ("copy", "文案")) if len(named[key]) > 1
    ]
    texts = _texts(boxes)
    prefix = f"第 {page} 页"
    default_pt = _default_size(prs)

    # The copy: named, or the text that reads like an offer.
    if named["copy"]:
        copy_element, copy_frame = named["copy"][0]
        copy_texts = _text_shapes(copy_element, boxes)
        column = (copy_frame.left, copy_frame.right)
    else:
        offers = [(el, box) for el, box in texts if _is_offer(el)]
        if not offers:
            raise PopError(f"{prefix}：找不到示例文案（像「全场7折起」「满1,000元减100元」这样的优惠文字）。{HOW_TO_NAME}")
        column = (min(box.left for _, box in offers), max(box.right for _, box in offers))
        copy_texts = offers
        copy_frame = None
    copy_top = min(box.top for _, box in copy_texts)

    # The logo: named, or the picture centred just above the copy.
    if named["logo"]:
        logo_element = named["logo"][0][0]
    else:
        logo_element, others = _find_logo(slide, boxes, column, copy_top, page_w * page_h)
        if logo_element is None:
            raise PopError(f"{prefix}：在文案上方找不到示例 Logo 图片。{HOW_TO_NAME}")
        if others:
            names = "、".join(f"「{_name(el)}」" for el in others)
            warnings.append(f"文案上方还有 {names} 也可能是 Logo，用的是「{_name(logo_element)}」；不对的话把正确的那张命名为 LOGO 再上传")

    logo_visible, logo_image, logo_mask_ = _visible_part(slide, logo_element, boxes[logo_element])
    if not named["copy"]:  # headings above the first offer ("精选商品"), lines between and just below
        copy_texts = _grow(copy_texts, texts, column, logo_visible.bottom)
        copy_top = min(box.top for _, box in copy_texts)
    copy_elements = [copy_element] if named["copy"] else _holders([el for el, _ in copy_texts], logo_element)

    problems = []
    levels = _levels(copy_texts, problems, default_pt, slide=slide, prs=prs)
    if problems:
        raise PopError(f"{prefix}：" + "；".join(problems))
    cn, en = levels[BODY]
    items = sample_items(copy_texts, [], default_pt, slide=slide, prs=prs)
    spec = Spec(
        cn_max_pt=round(cn.size_pt), en_ratio=en.size_pt / cn.size_pt, cn_bold=cn.bold, en_bold=en.bold,
        cn_tracking_pt=cn.tracking_pt, en_tracking_pt=en.tracking_pt,
        sample_density=max(1, sum(not item.heading for item in items)),
        single_max_pt=round(items[0].cn.size_pt) if len(items) == 1 else 0,  # Retail shows how big a single offer goes
        line_cm=_widest(items, copy_texts), body_line_cm=_widest(items, copy_texts, cn.size_pt),
        levels={
            name: Level(level_cn.size_pt / cn.size_pt, (level_en or en).size_pt / level_cn.size_pt,
                        level_cn.bold, (level_en or en).bold, level_cn.tracking_pt, (level_en or en).tracking_pt)
            for name, (level_cn, level_en) in levels.items() if name != BODY
        },
    )

    centre_line = (column[0] + column[1]) / 2
    if named["copy"]:
        copy_width = copy_frame.width
    else:
        copy_width = min(column[1] - column[0], page_w - 2 * SIDE_MARGIN_CM)
        copy_width = max(copy_width, min(page_w - 2 * SIDE_MARGIN_CM, MIN_COPY_WIDTH_CM))
    copy_bottom = max(box.top + _text_height(el, box.width, cn, en, spec) for el, box in copy_texts)
    logo = _logo(logo_element, boxes[logo_element], logo_visible, logo_image, logo_mask_, copy_width)
    gap = max(MIN_GAP_CM, copy_top - logo.visible.bottom)

    # How far logo + copy may reach: clear of the page's other content in their column.
    left, right = centre_line - copy_width / 2, centre_line + copy_width / 2
    dropped = {logo_element, *copy_elements}
    obstacles = [
        box for el, box in boxes.items()
        if el.tag in (qn("p:sp"), qn("p:pic")) and el not in dropped and not any(_is_inside(el, d) for d in dropped)
        and box.area < 0.5 * page_w * page_h and _visible_content(el) and box.overlaps_columns(left, right)
    ]
    top_limit = max([TOP_MARGIN_CM] + [box.bottom + CLEARANCE_CM for box in obstacles if box.bottom <= logo.visible.top + 0.2])
    if named["copy"]:
        bottom_limit = copy_frame.bottom
    else:
        bottom_limit = max(copy_bottom, FOUND_COPY_LOWEST * page_h)
    bottom_limit = min([bottom_limit, page_h - BOTTOM_MARGIN_CM] + [box.top - CLEARANCE_CM for box in obstacles if box.top >= copy_bottom - 0.2])

    if copy_width < MIN_COPY_WIDTH_CM or bottom_limit - top_limit < MIN_ROOM_CM:
        raise PopError(
            f"{prefix}：留给 Logo 和文案的地方太小（宽 {copy_width:.1f} cm，上下 {top_limit:.1f}–{bottom_limit:.1f} cm）。"
            + ("文案框的下边就是文案最多能排到的位置" if named["copy"] else HOW_TO_NAME)
        )
    if named["copy"] and copy_element.tag == qn("p:sp"):
        if copy_element.find(f"{qn('p:txBody')}/{qn('a:bodyPr')}/{qn('a:spAutoFit')}") is not None:
            warnings.append("文案框设置了「根据文字调整形状大小」，下边界就是示例文字的底边；需要更多空间时，改成「不自动调整」后把框往下拉")
        if copy_bottom > copy_frame.bottom + 0.5:
            warnings.append(
                f"示例文字超出了文案框（框高 {copy_frame.height:.1f} cm，文字约 {copy_bottom - copy_frame.top:.1f} cm）。"
                "文案最多只排到框的下边，请把文案框往下拉到文案最多能排到的位置"
            )
    return Sample(
        slide=slide, page=page, found=not (named["logo"] and named["copy"]), logo=logo, copy=copy_elements,
        column_x=centre_line, copy_width=copy_width, top_limit=top_limit, bottom_limit=bottom_limit,
        centre_y=(logo.visible.top + copy_bottom) / 2, gap_cm=gap, cn=cn, en=en, spec=spec, page_height=page_h,
        warnings=warnings, texts={name: (level_cn, level_en or en) for name, (level_cn, level_en) in levels.items()},
        items=items, logo_png=_png(logo_image) if logo_image is not None else None, page_width=page_w,
    )


TEXT_SCALES = {"small": 0.85, "normal": 1.0, "large": 1.15}  # 文字大小: the template's sizes times this
LOGO_SCALES = {"small": 0.75, "normal": 1.0, "large": 1.3}  # Logo 大小: the logo's area times this


def adjusted(sample, adjust):
    """The sample with the trial page's area and sizes (system design 8.1): logo + copy between
    top_cm and bottom_cm (from the top of the page, like PowerPoint's vertical position), no line
    wider than copy_width_cm, text and logo sizes one step smaller or bigger."""
    adjust = adjust or {}
    width, top, bottom = adjust.get("copy_width_cm"), adjust.get("top_cm"), adjust.get("bottom_cm")
    text, logo = TEXT_SCALES.get(adjust.get("text"), 1.0), LOGO_SCALES.get(adjust.get("logo"), 1.0)
    if not (width or top or bottom or text != 1.0 or logo != 1.0):
        return sample
    if top or bottom:
        sample = replace(sample, top_limit=top or sample.top_limit, bottom_limit=bottom or sample.bottom_limit)
    spec = sample.spec
    if width:
        spec = replace(spec, line_cm=min(spec.line_cm or width, width),
                       body_line_cm=min(spec.body_line_cm, width) if spec.body_line_cm else 0.0)
    if text != 1.0:
        spec = replace(spec, cn_max_pt=round(spec.cn_max_pt * text),
                       single_max_pt=round(spec.single_max_pt * text) if spec.single_max_pt else 0)
    if logo != 1.0:
        side = math.sqrt(logo)
        sample = replace(sample, logo=replace(sample.logo, area_cm2=sample.logo.area_cm2 * logo,
                                              max_width=sample.logo.max_width * side, max_height=sample.logo.max_height * side))
    return replace(sample, spec=spec, copy_width=min(sample.copy_width, width) if width else sample.copy_width)


# --- finding the copy and the logo -------------------------------------------------------------

def _texts(boxes):
    """(p:sp, Box) of every shape with text, top to bottom."""
    found = [(el, box) for el, box in boxes.items() if el.tag == qn("p:sp") and _shape_text(el).strip()]
    return sorted(found, key=lambda item: item[1].top)


def _is_offer(shape):
    for paragraph in shape.find(qn("p:txBody")).iter(qn("a:p")):
        text = _paragraph_text(paragraph)
        if _OFFER.search(text) and (_size_of(paragraph, shape) or MIN_COPY_PT) >= MIN_COPY_PT:
            return True
    return False


def _grow(copy_texts, texts, column, logo_bottom):
    """Add the copy's other lines: text in its column below the logo and above the last offer
    (headings such as 精选商品 / SELECTED ITEMS), and lines right below it."""
    left, right = column
    chosen = {el for el, _ in copy_texts}
    bottom = max(box.bottom for _, box in copy_texts)
    for el, box in texts:
        centred = box.overlaps_columns(left, right) and abs(box.center_x - (left + right) / 2) < 0.25 * (right - left) + 1
        if el in chosen or not centred or box.top < logo_bottom - 0.2:
            continue
        if box.top <= bottom or box.top - bottom <= 1.0:  # inside the copy block, or the next line under it
            if (_size_of(next(el.iter(qn("a:p"))), el) or MIN_COPY_PT) >= MIN_COPY_PT:
                chosen.add(el)
                bottom = max(bottom, box.bottom)
    return sorted([(el, box) for el, box in texts if el in chosen], key=lambda item: item[1].top)


def _holders(copy_shapes, logo_element):
    """What to leave out of every slide for the copy: each text shape, or the whole group around
    it when that group holds nothing but copy (and maybe the logo)."""
    chosen = set(copy_shapes)
    holders = []
    for shape in copy_shapes:
        holder, parent = shape, shape.getparent()
        while parent.tag == qn("p:grpSp"):
            members = [el for el in parent.iter(*SHAPE_TAGS) if el is not parent and el.tag != qn("p:grpSp")]
            if not all(el in chosen or el is logo_element or not _visible_content(el) for el in members):
                break
            holder, parent = parent, parent.getparent()
        if holder not in holders:
            holders.append(holder)
    return [h for h in holders if not any(_is_inside(h, other) for other in holders)]


def _find_logo(slide, boxes, column, copy_top, page_area):
    """The picture centred above the copy, nearest to it: (element, other candidates)."""
    left, right = column
    middle, width = (left + right) / 2, right - left
    candidates = []
    for el, box in boxes.items():
        if el.tag != qn("p:pic") or box.area >= 0.5 * page_area or box.area < 0.002 * page_area:
            continue
        visible = _visible_part(slide, el, box)[0]  # a picture's blank margin may reach into the copy
        if visible.bottom > copy_top + 0.5 or abs(visible.center_x - middle) > max(0.15 * width, 1.5):
            continue
        colours = _colour_families(slide, el)
        candidates.append((colours is not None and colours > 2, copy_top - visible.bottom, el))
    if not candidates:
        return None, []
    candidates.sort(key=lambda item: (item[0], item[1]))  # one-colour first, then nearest to the copy
    chosen = candidates[0][2]
    return chosen, [el for photo, _, el in candidates[1:] if not photo]


def _colour_families(slide, picture):
    """How many colour families the picture has (black, white, greys count as none); None for vector art."""
    image = _picture_image(slide, picture)
    if image is None:
        return None
    image = image.copy()
    image.thumbnail((120, 120))
    families = {}
    pixels = [p for p in _pixels(image) if p[3] > 128]
    for r, g, b, _ in pixels:
        high, low = max(r, g, b), min(r, g, b)
        if high > 50 and (high - low) / high > 0.3:
            hue = _hue(r, g, b) // 30
            families[hue] = families.get(hue, 0) + 1
    return sum(count >= 0.05 * len(pixels) for count in families.values()) if pixels else 0


def _hue(r, g, b):
    high, low = max(r, g, b), min(r, g, b)
    if high == low:
        return 0
    if high == r:
        return round(60 * ((g - b) / (high - low)) % 360)
    if high == g:
        return round(60 * ((b - r) / (high - low)) + 120)
    return round(60 * ((r - g) / (high - low)) + 240)


# --- the sample logo ---------------------------------------------------------------------------

def _visible_part(slide, element, frame):
    """(visible Box, image, mask) of a sample logo: a picture's frame minus its blank margin.
    Vector art and rectangles are their frame."""
    if element.tag != qn("p:pic"):
        return frame, None, None
    image = _picture_image(slide, element)
    if image is None:
        return frame, None, None
    mask = full_mask(image)
    box = visible_box(mask)
    if not box:
        return frame, image, mask
    scale_x, scale_y = frame.width / image.width, frame.height / image.height
    return Box(frame.left + box[0] * scale_x, frame.top + box[1] * scale_y,
               (box[2] - box[0]) * scale_x, (box[3] - box[1]) * scale_y), image, mask


def _logo(element, frame, visible, image, mask, copy_width):
    if element.tag != qn("p:pic"):  # a LOGO rectangle: the most a logo may take
        area = RECTANGLE_AREA_SHARE * frame.area
        return SampleLogo(
            element, _name(element), False, frame, area, min(frame.width, copy_width), frame.height, "000000", "默认黑色",
        )
    root = math.sqrt(visible.area)
    color, source = _logo_colour(element, image, mask)
    return SampleLogo(element, _name(element), True, visible, visible.area, min(copy_width, max(visible.width, 2.2 * root)), max(visible.height, 1.3 * root), color, source)


def _picture_image(slide, picture):
    """The picture as RGBA (PowerPoint's crop applied), or None for vector art Pillow can't draw."""
    blip = picture.find(f".//{qn('a:blip')}")
    if blip is None:
        return None
    rel_id = blip.get(qn("r:embed"))
    if rel_id is None:
        svg = blip.find(f".//{SVG_BLIP}")
        rel_id = svg.get(qn("r:embed")) if svg is not None else None
    if rel_id is None or rel_id not in slide.part.rels:
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(slide.part.related_part(rel_id).blob)) as source:
                if source.format in ("WMF", "EMF") or max(source.size) < 64 or source.width * source.height > MAX_PIXELS:
                    return None  # vector art, a tiny preview, or too big to look at: the frame stands for it
                image = source.convert("RGBA")
    except Exception:
        return None
    crop = picture.find(f".//{qn('a:srcRect')}")
    if crop is not None:
        cut = {side: int(crop.get(side, "0")) / 100000 for side in ("l", "t", "r", "b")}
        box = (round(cut["l"] * image.width), round(cut["t"] * image.height),
               round(image.width * (1 - cut["r"])), round(image.height * (1 - cut["b"])))
        if box[2] > box[0] and box[3] > box[1]:
            image = image.crop(box)
    return image


def _png(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


PPT_LOGO_COLOUR_SOURCES = {"000000": "PowerPoint 亮度 -100%", "FFFFFF": "PowerPoint 亮度 +100%"}


def _logo_colour(picture, image, mask):
    """The colour logos take on this template: black, as Retail's POP rules say, or white on dark
    templates. PowerPoint's brightness effect on the sample logo decides, else its own colour."""
    lum = picture.find(f".//{qn('a:blip')}/{qn('a:lum')}")
    bright = int(lum.get("bright", "0")) if lum is not None else 0
    if bright <= -70000:
        return "000000", PPT_LOGO_COLOUR_SOURCES["000000"]
    if bright >= 70000:
        return "FFFFFF", PPT_LOGO_COLOUR_SOURCES["FFFFFF"]
    if image is None:
        return "000000", "矢量图，默认黑色"
    small = image.resize((min(image.width, 160), min(image.height, 160)))
    weights = mask.resize(small.size)
    solid = [p[:3] for p, m in zip(_pixels(small), _pixels(weights)) if m > 200]
    if not solid:
        return "000000", "默认黑色"
    if sum(max(p) < 80 for p in solid) >= 0.8 * len(solid):
        return "000000", "示例 Logo 是黑色"
    if sum(min(p) > 200 for p in solid) >= 0.8 * len(solid):
        return "FFFFFF", "示例 Logo 是白色"
    return "000000", "按 POP 规则用黑色（示例 Logo 是彩色的）"


# --- shapes and their frames -------------------------------------------------------------------

def _named(boxes):
    named = {"logo": [], "copy": []}
    for element, box in boxes.items():
        name = _name(element).strip()
        if name.lower() in LOGO_NAMES:
            named["logo"].append((element, box))
        elif name.lower() in COPY_NAMES:
            named["copy"].append((element, box))
    for found in named.values():
        found.sort(key=lambda item: item[1].top)
    return named


def _name(element):
    return element[0].find(qn("p:cNvPr")).get("name", "")


def is_marker(element):
    return _name(element).strip().lower() in LOGO_NAMES | COPY_NAMES


def _contains_any(element, others):
    return any(other is not element and _is_inside(other, element) for other in others)


def _is_inside(element, container):
    parent = element.getparent()
    while parent is not None:
        if parent is container:
            return True
        parent = parent.getparent()
    return False


def _visible_content(element):
    """Pictures, text, and groups holding them; empty boxes and lines don't count."""
    if element.tag == qn("p:pic"):
        return True
    if element.tag == qn("p:sp"):
        return bool(_shape_text(element).strip())
    if element.tag == qn("p:grpSp"):
        return any(_visible_content(el) for el in element if el.tag in SHAPE_TAGS)
    return element.tag == qn("p:graphicFrame")


def _identity(x, y, w, h):
    return x, y, w, h


def _inherited_frames(slide):
    # Placeholders without a frame of their own take the layout's; python-pptx resolves that.
    frames = {}
    for shape in slide.shapes:
        if shape.is_placeholder and None not in (shape.left, shape.top, shape.width, shape.height):
            frames[shape._element] = (shape.left, shape.top, shape.width, shape.height)
    return frames


def _xfrm(element):
    if element.tag == qn("p:grpSp"):
        return element.find(f"{qn('p:grpSpPr')}/{qn('a:xfrm')}")
    if element.tag == qn("p:graphicFrame"):
        return element.find(qn("p:xfrm"))
    return element.find(f"{qn('p:spPr')}/{qn('a:xfrm')}")


def _frame(element, inherited):
    xfrm = _xfrm(element)
    off = ext = None
    if xfrm is not None:
        off, ext = xfrm.find(qn("a:off")), xfrm.find(qn("a:ext"))
    if off is None or ext is None:
        return inherited.get(element, (0, 0, 0, 0))
    return int(off.get("x")), int(off.get("y")), int(ext.get("cx")), int(ext.get("cy"))


def _shapes(container, transform, inherited):
    """(element, Box) for every shape under `container`, inside groups too, in slide coordinates."""
    for element in container:
        if element.tag not in SHAPE_TAGS:
            continue
        x, y, w, h = transform(*_frame(element, inherited))
        yield element, Box(x / EMU_PER_CM, y / EMU_PER_CM, w / EMU_PER_CM, h / EMU_PER_CM)
        if element.tag == qn("p:grpSp"):
            yield from _shapes(element, _child_transform(element, transform), inherited)


def _child_transform(group, parent):
    """Group members are positioned in the group's own coordinates (chOff / chExt)."""
    xfrm = _xfrm(group)
    off, ext = xfrm.find(qn("a:off")), xfrm.find(qn("a:ext"))
    ch_off, ch_ext = xfrm.find(qn("a:chOff")), xfrm.find(qn("a:chExt"))
    ox, oy = int(off.get("x")), int(off.get("y"))
    cx, cy = (int(ch_off.get("x")), int(ch_off.get("y"))) if ch_off is not None else (ox, oy)
    sx = int(ext.get("cx")) / int(ch_ext.get("cx")) if ch_ext is not None and int(ch_ext.get("cx")) else 1.0
    sy = int(ext.get("cy")) / int(ch_ext.get("cy")) if ch_ext is not None and int(ch_ext.get("cy")) else 1.0

    def transform(x, y, w, h):
        return parent(ox + (x - cx) * sx, oy + (y - cy) * sy, w * sx, h * sy)

    return transform


# --- the sample copy's look --------------------------------------------------------------------

def _text_shapes(copy, boxes):
    """(p:sp, Box) of the text shapes making up 文案, top to bottom."""
    shapes = [copy] if copy.tag == qn("p:sp") else copy.iter(qn("p:sp"))
    found = [(shape, boxes[shape]) for shape in shapes if shape.find(qn("p:txBody")) is not None]
    return sorted(found, key=lambda item: item[1].top)


def _text_height(shape, width_cm, cn, en, spec):
    """About how tall the sample text in a text box is, measured the way the copy will be."""
    height = 0.0
    for paragraph in shape.find(qn("p:txBody")).iter(qn("a:p")):
        text = _paragraph_text(paragraph).strip()
        if not text:
            continue
        rpr = next((r.find(qn("a:rPr")) for r in paragraph.iter(qn("a:r")) if r.find(qn("a:rPr")) is not None), None)
        script = "cn" if _CJK.search(text) else "latin"
        size = _size_of(paragraph, shape) or (cn.size_pt if script == "cn" else en.size_pt)
        bold = rpr is not None and rpr.get("b") in ("1", "true")
        height += len(wrap(text, script, size, max(width_cm, 1.0), bold)) * line_height_cm(size, spec)
    return height


def _shape_text(shape):
    body = shape.find(qn("p:txBody"))
    return "".join(t.text or "" for t in body.iter(qn("a:t"))) if body is not None else ""


def _paragraph_text(paragraph):
    return "".join(t.text or "" for t in paragraph.iter(qn("a:t")))


def _size_of(paragraph, shape, default_pt=None):
    """The paragraph's text size in pt: its first run's, else the text box's own list style. With
    `default_pt` (the deck's default text size), a plain text box's line without either shows
    that, shrunk as the box shrinks its text; a placeholder's comes from the layout: None."""
    for run in paragraph.iter(qn("a:r")):
        rpr = run.find(qn("a:rPr"))
        if rpr is not None and rpr.get("sz"):
            return int(rpr.get("sz")) / 100
    paragraph_default = paragraph.find(f"{qn('a:pPr')}/{qn('a:defRPr')}")
    if paragraph_default is not None and paragraph_default.get("sz"):
        return int(paragraph_default.get("sz")) / 100
    level = int(paragraph.pPr.get("lvl", "0")) if paragraph.pPr is not None else 0
    style = shape.find(f"{qn('p:txBody')}/{qn('a:lstStyle')}/{qn('a:lvl' + str(level + 1) + 'pPr')}/{qn('a:defRPr')}")
    if style is not None and style.get("sz"):
        return int(style.get("sz")) / 100
    if default_pt is None or shape.find(f"{qn('p:nvSpPr')}/{qn('p:nvPr')}/{qn('p:ph')}") is not None:
        return None
    autofit = shape.find(f"{qn('p:txBody')}/{qn('a:bodyPr')}/{qn('a:normAutofit')}")
    scale = int(autofit.get("fontScale", "100000")) / 100000 if autofit is not None else 1.0
    return round(default_pt * scale, 1)


def _default_size(prs):
    """The deck's default text size in pt: what a text box shows for text without a size of its own."""
    style = prs.part._element.find(f"{qn('p:defaultTextStyle')}/{qn('a:lvl1pPr')}/{qn('a:defRPr')}")
    return int(style.get("sz")) / 100 if style is not None and style.get("sz") else DEFAULT_TEXT_PT


def _paragraph_places(shape, box, default_pt=None):
    """[(top, bottom, paragraph)]: about where each of the text box's paragraphs sits on the page
    (cm), from its size, line spacing and the space around it. Close enough to read lines from
    text boxes laid over each other (the Chinese in one, each English line in its own) in order."""
    body = shape.find(qn("p:txBody"))
    body_pr = body.find(qn("a:bodyPr"))
    width = max(box.width - _inset(body_pr, "lIns", 91440) - _inset(body_pr, "rIns", 91440), 1.0)
    places, top, size = [], 0.0, default_pt or DEFAULT_TEXT_PT
    for paragraph in body.iter(qn("a:p")):
        end = paragraph.find(qn("a:endParaRPr"))
        size = _size_of(paragraph, shape, default_pt) or (int(end.get("sz")) / 100 if end is not None and end.get("sz") else size)
        text = _paragraph_text(paragraph).strip()
        lines = len(wrap(text, "cn" if _CJK.search(text) else "latin", size, width, False)) if text else 1
        before = _spacing_pt(paragraph, "a:spcBef") * CM_PER_PT
        spacing = paragraph.find(f"{qn('a:pPr')}/{qn('a:lnSpc')}/{qn('a:spcPts')}")
        line = int(spacing.get("val")) / 100 * CM_PER_PT if spacing is not None else size * 1.2 * CM_PER_PT * _line_share(paragraph)
        places.append((top + before, top + before + lines * line, paragraph))
        top += before + lines * line + _spacing_pt(paragraph, "a:spcAft") * CM_PER_PT
    room = max(box.height - _inset(body_pr, "tIns", 45720) - _inset(body_pr, "bIns", 45720) - top, 0.0)
    anchor = body_pr.get("anchor", "t") if body_pr is not None else "t"
    shift = box.top + _inset(body_pr, "tIns", 45720) + {"ctr": room / 2, "b": room}.get(anchor, 0.0)
    return [(shift + start, shift + end, paragraph) for start, end, paragraph in places]


def _inset(body_pr, name, emu):
    return int(body_pr.get(name, emu) if body_pr is not None else emu) / EMU_PER_CM


def _spacing_pt(paragraph, tag):
    points = paragraph.find(f"{qn('a:pPr')}/{qn(tag)}/{qn('a:spcPts')}")
    return int(points.get("val")) / 100 if points is not None else 0.0


def _line_share(paragraph):
    share = paragraph.find(f"{qn('a:pPr')}/{qn('a:lnSpc')}/{qn('a:spcPct')}")
    return int(share.get("val")) / 100000 if share is not None else 1.0


def _is_script(text, script):
    return bool(_CJK.search(text)) if script == "cn" else bool(_LATIN.search(text)) and not _CJK.search(text)


@dataclass
class SampleItem:
    """One offer item (or heading) of the sample copy: its Chinese line and the English under it."""

    cn: SampleText
    en: SampleText = None
    text: str = None  # the Chinese line with a figure from a text box of its own put in its gap

    @property
    def heading(self):
        return is_heading(self.text or _paragraph_text(self.cn.paragraph))

    @property
    def pair(self):
        cn = (self.text or _paragraph_text(self.cn.paragraph)).strip()
        return cn, _paragraph_text(self.en.paragraph).strip() if self.en else ""


def sample_items(texts, problems, default_pt=None, **context):
    """The sample copy as items, in reading order (top to bottom on the page, also across text
    boxes laid over each other): a Chinese paragraph starts an item, the English paragraph after
    it belongs to it. A figure in a text box of its own, over a gap in a Chinese line (全场 2 折起
    with a big 2), goes into that line. A line in a plain text box without a size of its own
    shows the deck's default size; one in a placeholder takes the layout's, which isn't read: it
    doesn't count, and is only a problem when nothing else can be read."""
    places = sorted(
        ((top, bottom, shape, box, paragraph) for shape, box in texts
         for top, bottom, paragraph in _paragraph_places(shape, box, default_pt)),
        key=lambda place: place[0],
    )
    lines = [place for place in places if _is_script(_paragraph_text(place[4]), "cn")]
    merged, used = {}, set()
    for top, bottom, shape, box, paragraph in places:
        figure = _paragraph_text(paragraph).strip()
        if not _FIGURES.match(figure):
            continue
        middle = (top + bottom) / 2
        for line_top, line_bottom, _, line_box, line in lines:
            text = merged.get(line, _paragraph_text(line).strip())
            if line_top <= middle <= line_bottom and line_box.left <= box.center_x <= line_box.right and _GAP.search(text):
                merged[line] = _GAP.sub(figure, text, count=1)
                used.add(paragraph)
                break
    items, unsized = [], []
    for _, _, shape, _, paragraph in places:
        text = _paragraph_text(paragraph).strip()
        if paragraph in used:
            continue
        if _is_script(text, "cn"):
            cn = _paragraph_sample(shape, paragraph, "cn", unsized, default_pt, **context)
            items.append(SampleItem(cn, text=merged.get(paragraph)) if cn is not None else None)
        elif _is_script(text, "en") and items and items[-1] is not None and items[-1].en is None:
            items[-1].en = _paragraph_sample(shape, paragraph, "en", unsized, default_pt, **context)
    items = [item for item in items if item is not None]
    if not items:
        problems.extend(unsized)
    return items


def _levels(texts, problems, default_pt=None, **context):
    """{level: (Chinese, English)} of the sample copy (system design 8.1):
    - body: the most common size of the offer items, leaving out a first offer item (it may be the
      hero); on a tie, the larger: a long item shrunk to stay on one line isn't the body size;
    - hero: a first item with figures, more than 5% bigger than the body;
    - heading: the first short line without figures (精选商品, 会员礼赠).
    A level the sample doesn't show is left out; the generator then uses the body's."""
    items = sample_items(texts, problems, default_pt, **context)
    if not items:
        problems.append("示例文案里没有中文，读不出中文的字体和字号")
        return {}
    offers = [item for item in items if not item.heading] or items
    candidates = offers[1:] if offers[0] is items[0] and len(offers) > 1 else offers
    sizes = [round(item.cn.size_pt, 1) for item in candidates]
    body_size = max(set(sizes), key=lambda size: (sizes.count(size), size))
    body = next(item for item in candidates if round(item.cn.size_pt, 1) == body_size)
    fallback_en = body.en or next((item.en for item in items if item.en), None) or _first(texts, "en", problems, default_pt, **context)
    if fallback_en is None:
        return {}
    levels = {BODY: (body.cn, body.en or fallback_en)}
    first = items[0]
    if not first.heading and first is not body and first.cn.size_pt > 1.05 * body.cn.size_pt:
        levels[HERO] = (first.cn, first.en)
    heading = next((item for item in items if item.heading), None)
    if heading is not None and heading is not body:
        levels[HEADING] = (heading.cn, heading.en)
    return levels


def _widest(items, texts, size_pt=None):
    """Retail's widest Chinese line on the sample (cm), as printed (no wider than its text box);
    with size_pt, among the lines of that size only (the body)."""
    boxes = {id(shape): box for shape, box in texts}
    widths = []
    for item in items:
        if size_pt is not None and abs(item.cn.size_pt - size_pt) > 0.5:
            continue
        text = _paragraph_text(item.cn.paragraph).strip()
        width = width_cm(text, "cn", item.cn.size_pt, item.cn.bold, item.cn.tracking_pt)
        box = boxes.get(id(item.cn.shape))
        widths.append(min(width, box.width) if box else width)
    return round(max(widths, default=0.0), 2)


def _paragraph_sample(shape, paragraph, script, problems, default_pt=None, **context):
    runs = list(paragraph.iter(qn("a:r")))
    run = next((r for r in runs if _is_script(r.findtext(qn("a:t")) or "", script)), runs[0])
    return _sample_text(shape, paragraph, run, script, problems, default_pt, **context)


def _first(texts, script, problems, default_pt=None, **context):
    label = "中文" if script == "cn" else "英文"
    for shape, _ in texts:
        for paragraph in shape.find(qn("p:txBody")).iter(qn("a:p")):
            if not _is_script(_paragraph_text(paragraph), script):
                continue
            runs = list(paragraph.iter(qn("a:r")))
            run = next((r for r in runs if _is_script(r.findtext(qn("a:t")) or "", script)), runs[0])
            return _sample_text(shape, paragraph, run, script, problems, default_pt, **context)
    problems.append(f"示例文案里没有{label}，读不出{label}的字体和字号")
    return None


def _sample_text(shape, paragraph, run, script, problems, default_pt=None, **context):
    original_size = _size_of(paragraph, shape, default_pt)
    own_size = any(node.get("sz") for node in paragraph.iter(qn("a:rPr")))
    paragraph, run = styles.materialize(shape, paragraph, run, **context)
    rpr = run.find(qn("a:rPr"))
    size = int(rpr.get("sz")) / 100 if rpr.get("sz") else original_size
    autofit = shape.find(f"{qn('p:txBody')}/{qn('a:bodyPr')}/{qn('a:normAutofit')}")
    if not own_size and autofit is not None and size is not None:
        size = round(size * int(autofit.get("fontScale", "100000")) / 100000, 1)
    if size is None:
        problems.append(f"读不到「{run.findtext(qn('a:t'))}」的字号，请在 PowerPoint 里给它设一个明确的字号")
        return None
    fonts = {tag: rpr.find(qn(f"a:{tag}")) if rpr is not None else None for tag in ("latin", "ea")}
    order = ("ea", "latin") if script == "cn" else ("latin", "ea")
    font = next((fonts[tag].get("typeface") for tag in order if fonts[tag] is not None), "跟随模板")
    return SampleText(
        shape=shape, paragraph=paragraph, run=run, size_pt=size,
        bold=rpr is not None and rpr.get("b") in ("1", "true"), font=font, color=styles.text_color(rpr, context.get("slide")),
    )


def _pixels(image):
    return list(image.get_flattened_data() if hasattr(image, "get_flattened_data") else image.getdata())
