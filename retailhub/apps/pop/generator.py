"""Build the POP deck (system design 8.2): every slide is a copy of the template's sample page
without its sample logo and copy; then the brand's logo, in the template's colour and sized for
the space left by the Chinese-above-English offer pairs. Copy follows the
sample's style (Retail's POP rules). Logo and copy together are centred on the sample's centre
line, within the room the page leaves them, and go back into the sample's layer order.
"""

import io
import math
import re
import shutil
import tempfile
from copy import deepcopy
from dataclasses import dataclass, field, replace, asdict
from pathlib import Path
from typing import BinaryIO

from django.conf import settings
from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.util import Cm, Pt

from django.utils.translation import gettext_lazy

from apps.pop import layout, learn, composition, structure, validation, logo_contrast, render
from apps.pop.errors import PopError
from apps.pop.logos import LogoError, draw_logo, logo_mask, print_dpi
from apps.pop.pairs import offer_pairs, scope_on_own_line
from apps.pop.textfit import BODY, CM_PER_PT, HERO, NOTE, fit_pairs, fit_text, line_height_cm, space_before, two_offers, width_cm

# Final-font ink can descend below the logical last line box: keep 2.5 mm inside the chosen area.
COPY_TAIL_CLEARANCE_CM = 0.25

_TEXT_ONLY = re.compile(r"[\s，。；：、！？（）()]")
R_NAMESPACE = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
# Parts a copied shape may share with the sample page: pictures and media, never written to.
SHAREABLE = {
    RT.IMAGE, RT.MEDIA, RT.VIDEO, RT.AUDIO,
    "http://schemas.microsoft.com/office/2007/relationships/media",
    "http://schemas.microsoft.com/office/2007/relationships/hdphoto",
}
LINKS = {qn("a:hlinkClick"), qn("a:hlinkMouseOver")}
FILLS = ("a:noFill", "a:solidFill", "a:gradFill", "a:blipFill", "a:pattFill", "a:grpFill")
AUTOFITS = ("a:noAutofit", "a:normAutofit", "a:spAutoFit")


@dataclass
class Page:
    brand_name: str
    text_cn: str
    text_en: str
    logo_path: Path | BinaryIO | None = None  # an image file, or image bytes for the template preview
    logo_scale: float = 1.0  # the brand's display size (1.0 = the template's logo size)
    items: list | None = None  # [(Chinese, English), ...] when the items are known already (re-laying a finished POP)
    mechanics: tuple | list = ()  # checked hints only; effective text remains authoritative
    copy_source: str = "provided"
    layout_rank: int = 0  # internal bounded retry, never a user engine/strategy selector
    logo_percent: int = 100  # page-only multiplier, relative to the automatic fit


@dataclass
class PageResult:
    cn_pt: int
    en_pt: int
    overflow: bool
    itemized: bool
    logo_missing: bool
    logo_width_cm: float = 0.0
    logo_height_cm: float = 0.0
    logo_dpi: int = 0  # the logo file's resolution at the size it prints
    sizes: list = field(default_factory=list)  # [(level, Chinese pt, English pt)] item by item
    top_cm: float = 0.0  # where logo + copy start and end on the page
    bottom_cm: float = 0.0

    notes: list = field(default_factory=list)  # page checks (page_checks), for Retail to look at
    cn_lines: list = field(default_factory=list)  # the Chinese lines as laid out, top to bottom
    plan: dict = field(default_factory=dict)  # source/ownership, winner and exact line instances

    @property
    def logo_low_res(self):
        return bool(self.logo_dpi) and self.logo_dpi < settings.POP_LOGO_MIN_DPI


@dataclass
class _Logo:
    width: float
    height: float
    png: bytes | None = None  # None: the brand name stands in
    dpi: int = 0
    lines: tuple = ()
    size_pt: int = 0
    auto_factor: float = 1.0
    auto_width_cm: float = 0.0


def build_deck(template_path, pages, out_path, page=None, learned=None, progress=None, adjust=None, blank=False,
               *, logo_background=None):
    """One slide per Page on the template's sample page; with `learned` (from finished POPs, see
    apps.pop.learn) the layout learned from them replaces what the sample page alone says, and
    `adjust` (the trial page, layout.adjusted) applies on top. With `blank`, one more slide at the
    end: the sample page without its sample logo and copy (the trial sketches draw on it).
    The caller supplies the optional clean raster; writing a deck does not start a renderer.
    progress(stage, done): ("layout", n) after each page, ("file", n) before saving."""
    prs = Presentation(template_path)
    sample = template_sample(prs, page, learned, adjust)
    originals = list(prs.slides._sldIdLst)
    mode = (adjust or {}).get("logo_color", "auto")
    results = []
    for item in pages:
        results.append(add_page(prs, sample, item, logo_mode=mode, logo_background=logo_background)[0])
        if progress:
            progress("layout", len(results))
    if blank:
        add_blank(prs, sample)
    _drop_slides(prs, originals)
    if progress:
        progress("file", len(results))
    prs.save(out_path)
    # Validate against effective input/plan, not by treating the saved PPT as its own oracle.
    if blank:
        checked = io.BytesIO()
        # The trial background slide is not a copy page; inspect only the generated prefix.
        prefix = list(prs.slides._sldIdLst)[-1:]
        _drop_slides(prs, prefix)
        prs.save(checked)
        checked.seek(0)
        issues = validation.check_written(checked, [result.plan for result in results])
    else:
        if hasattr(out_path, "seek"):
            out_path.seek(0)
        issues = validation.check_written(out_path, [result.plan for result in results])
    if issues:
        raise PopError(f"排版输出内容与冻结输入/计划不一致：{issues[:3]}")
    return results


def template_sample(prs, page=None, learned=None, adjust=None):
    sample = layout.inspect(prs, page)
    sample = learn.apply(sample, learned) if learned else sample
    return layout.adjusted(sample, adjust) if adjust else sample


@dataclass
class PagePlan:
    """Where everything on one page goes (cm from the page's top left): the logo (or the brand name)
    from `top`, then the copy from `copy_top`, centred on the sample's column."""

    logo: object  # _Logo
    pairs: list
    itemized: bool
    fit: object  # textfit.Fit
    top: float
    copy_top: float
    height: float  # logo + gap + copy
    spec: object = None  # resolved page style, shared by PPT writing and quick preview
    document: object = None
    candidate_id: str = ""
    candidate_count: int = 1
    owners: list = field(default_factory=list)
    score: tuple = ()
    logo_color: str = "000000"
    logo_color_reason: str = "background-unavailable"


def _auto_factor(sample, item, logo, mask, layout, room):
    """A modest adjustment to the template/brand fit, measured before any page override."""
    def ramp(value):
        return max(0.0, min(1.0, value))

    # Measure laid-out lines and actual spacing, not item counts or source character counts.
    used = logo.height + layout.gap_cm + layout.fit.height_cm
    fill = used / room
    # Keep ordinary pages close to the sample. Reserve the whole gap for growth,
    # but don't shrink a thin mark just because its gap is taller than the mark.
    sparse = ramp((.50 - fill) / .20)
    occupied_gap = min(layout.gap_cm, logo.height, max(sample.gap_cm, layout.gap_cm / 2))
    packed = (logo.height + layout.fit.height_cm + occupied_gap) / room
    crowded = 1.0 if layout.fit.overflow else ramp((packed - .80) / .20)

    # Ink coverage of the trimmed mask distinguishes fine strokes from a filled badge
    # even when both logos have the same outer proportions.
    ink = sum(i * count for i, count in enumerate(mask.histogram())) / (255 * mask.width * mask.height)
    aspect = mask.width / mask.height
    long_mark = ramp((aspect - 4) / 5)
    upright = ramp(1.5 - aspect)
    light = ramp((.25 - ink) / .20)
    heavy = ramp((ink - .65) / .30)
    growth = .16 * sparse * (1 - .6 * upright) * (1 - heavy) + .08 * max(light, long_mark) * (1 - crowded)
    reduction = .18 * crowded * (1 - .7 * long_mark) + .14 * heavy
    factor = max(.80, min(1.22, 1 + growth - reduction))
    if factor <= 1:
        return factor

    # Enlarge only into free space on BOTH sides of the intended centre. A named
    # rectangle is a hard envelope; a picture's inferred width is only a reference
    # for long wordmarks. Never create a new low-resolution warning to fill space.
    half_room = min(sample.centre_y - sample.top_limit, sample.top_limit + room - sample.centre_y)
    max_width = sample.logo.max_width * item.logo_scale
    if sample.logo.picture:
        max_width *= 1 + .22 * long_mark
    if settings.POP_LOGO_MIN_DPI > 0:
        max_width = min(max_width, mask.width * 2.54 / settings.POP_LOGO_MIN_DPI)
    return max(1.0, min(factor, max_width / logo.width, sample.copy_width / logo.width,
                        sample.logo.max_height * item.logo_scale / logo.height,
                        1 + (2 * half_room - used) / logo.height))


def _copy_not_worse(base, proposal):
    """A better aggregate score can still hide a smaller individual offer or extra line."""
    if base.fit.overflow:
        return not proposal.fit.overflow or proposal.fit.height_cm + proposal.gap_cm <= base.fit.height_cm + base.gap_cm
    if proposal.fit.overflow or proposal.pairs != base.pairs or proposal.score > base.score:
        return False
    for old, new in zip(base.fit.blocks, proposal.fit.blocks, strict=True):
        if new.cn_pt < old.cn_pt or new.en_pt < old.en_pt:
            return False
        if len(new.cn_lines) > len(old.cn_lines) or len(new.en_lines) > len(old.en_lines):
            return False
        # Keep breathing room instead of further enlarging a wrapped headline.
        # Its native PowerPoint ink can already be wider than the measured lines.
        if old.role == HERO and ((len(old.cn_lines) > 1 and new.cn_pt > old.cn_pt)
                                 or (len(old.en_lines) > 1 and new.en_pt > old.en_pt)):
            return False
    return True


def _compose_page(sample, item, document, logo, mask, room):
    def candidates(height):
        return composition.candidates(document.pairs, sample.copy_width, room, sample.spec, height,
                                      sample.gap_cm, itemized=document.itemized, document=document)

    plans = candidates(logo.height)
    # Use the first plan for the size decision on every retry. Replaying a different
    # text candidate must not feed a new logo size back into the candidate list.
    # Text-only substitutes and re-layout comparisons with only a sample's
    # pre-built item list retain their original reference dimensions.
    if mask is not None and room > 0:
        base = plans[0]
        if item.text_cn or item.text_en:
            logo.auto_factor = _auto_factor(sample, item, logo, mask, base, room)
        logo.auto_width_cm = logo.width * logo.auto_factor
        width = min(sample.copy_width, logo.auto_width_cm * (item.logo_percent / 100))
        height = logo.height * (width / logo.width)
        if item.logo_percent != 100:
            # The user's requested size wins; the usual text fitting and overflow rules still apply.
            plans = candidates(height)
        elif logo.auto_factor > 1:
            # Reuse the exact lines and fonts. Drop only alternatives that no longer fit.
            fitting = [p for p in plans if height + p.gap_cm + p.fit.height_cm <= room + 1e-8]
            if fitting:
                plans = fitting
        elif logo.auto_factor < 1:
            # Freeing height may let the copy recover a larger font or avoid a dense fallback.
            alternatives = candidates(height)
            if _copy_not_worse(base, alternatives[0]):
                plans = alternatives
        logo.width, logo.height = width, height
    laid = plans[min(max(0, item.layout_rank), len(plans) - 1)]
    laid.candidate_count = len(plans)
    return laid


def plan_page(sample, item, *, logo_mode="auto", logo_background=None):
    logo, mask = _logo(item, sample)
    document = structure.parse(item.text_cn, item.text_en, mechanics=item.mechanics, provided_pairs=item.items)
    bottom = sample.bottom_limit - COPY_TAIL_CLEARANCE_CM
    laid = _compose_page(sample, item, document, logo, mask, bottom - sample.top_limit)
    fit, gap = laid.fit, laid.gap_cm
    block = logo.height + gap + fit.height_cm
    top = max(sample.top_limit, min(sample.centre_y - block / 2, bottom - block))
    mark_width = logo.width if mask is not None else min(logo.width, max(
        (width_cm(line, "latin", logo.size_pt, sample.en.bold) for line in logo.lines), default=0))
    color, reason = logo_contrast.choose(sample, logo_mode, logo_background, top=top,
                                        width=mark_width, height=logo.height)
    if mask is not None:
        logo.png = draw_logo(mask, color, logo.width)
        logo.dpi = round(print_dpi(mask.width, logo.width))
    return PagePlan(logo, laid.pairs, document.itemized, fit, top, top + logo.height + gap, block, laid.spec,
                    document, laid.candidate_id, laid.candidate_count, laid.owners, laid.score, color, reason)


def add_blank(prs, sample):
    """The sample page without its sample logo and copy, appended to the deck."""
    slide = prs.slides.add_slide(sample.slide.slide_layout)
    for placeholder in list(slide.placeholders):
        placeholder._element.getparent().remove(placeholder._element)
    for anchor in _copy_sample(sample, slide).values():
        anchor.getparent().remove(anchor)
    return slide


def prepare_logo_background(template_path, page=None, learned=None, *, mode="auto", snapshot=None):
    """Optional single clean slide, rendered just like the trial background. Never measure the sample itself."""
    if mode in logo_contrast.MANUAL or not render.available():
        return None
    prs = layout.open_presentation(template_path)
    sample = template_sample(prs, page, learned)
    if not logo_contrast.uses_background(sample, mode):
        return None
    originals = list(prs.slides._sldIdLst)
    add_blank(prs, sample)
    _drop_slides(prs, originals)
    try:
        with tempfile.TemporaryDirectory(prefix="pop-logo-background-") as folder:
            work = Path(folder)
            deck = work / "background.pptx"
            prs.save(deck)
            picture = render.background(deck, work / "image")
            if picture is not None and snapshot is not None:
                shutil.copyfile(picture, snapshot)
                picture = snapshot
            return logo_contrast.load_background(picture)
    except (OSError, render.RenderError):
        return None  # normal delivery validation remains independent and can still report errors


def add_page(prs, sample, item, *, logo_mode="auto", logo_background=None):
    """(PageResult, slide): one POP slide for `item`, appended to the deck."""
    slide = prs.slides.add_slide(sample.slide.slide_layout)
    for placeholder in list(slide.placeholders):
        placeholder._element.getparent().remove(placeholder._element)
    anchors = _copy_sample(sample, slide)
    plan = plan_page(sample, item, logo_mode=logo_mode, logo_background=logo_background)
    logo, pairs, itemized, fit, top, block = plan.logo, plan.pairs, plan.itemized, plan.fit, plan.top, plan.height
    _put_logo(slide, sample, logo, top, item.brand_name, anchors["logo"], plan.logo_color)
    _add_copy(slide, replace(sample, spec=plan.spec), fit, plan.copy_top, anchors["copy"])
    for anchor in anchors.values():
        anchor.getparent().remove(anchor)
    drawn = logo.png is not None
    return PageResult(
        fit.cn_pt, fit.en_pt, fit.overflow, itemized, not drawn,
        round(logo.width, 2) if drawn else 0.0, round(logo.height, 2) if drawn else 0.0, logo.dpi,
        [(block.role, block.cn_pt, block.en_pt) for block in fit.blocks], round(top, 2), round(top + block, 2),
        page_checks(pairs, fit, sample.spec, block / max(sample.bottom_limit - sample.top_limit, 0.01))
        + (["bilingual"] if "bilingual" in plan.document.issues else [])
        + [f"bilingual-detail:{cn} / {en}" for cn, en in plan.document.review_copy],
        [line for laid in fit.blocks for line in laid.cn_lines],
        plan_manifest(sample, item, plan),
    ), slide


def plan_manifest(sample, item, plan):
    """An effective-input/ownership snapshot plus exact planned lines, independent of saved PPT."""
    lines, cursor = [], plan.copy_top
    for index, (pair, block, owner) in enumerate(zip(plan.pairs, plan.fit.blocks, plan.owners)):
        cursor += space_before(plan.fit.blocks, index, plan.spec)
        for language, text_lines, size in (("cn", block.cn_lines, block.cn_pt), ("en", block.en_lines, block.en_pt)):
            if language == "en" and text_lines:
                cursor += plan.spec.inner_gap_cm
            for text in text_lines:
                height = line_height_cm(size, plan.spec)
                lines.append(dict(text=text, language=language, role=block.role, owner_id=owner,
                                  size_pt=size, top_cm=cursor, line_height_cm=height))
                cursor += height
    return dict(schema=1, source_cn=plan.document.text_cn, source_en=plan.document.text_en,
                source_brand=item.brand_name, copy_source=item.copy_source,
                logo=dict(auto_factor=plan.logo.auto_factor, auto_width_cm=plan.logo.auto_width_cm,
                          page_percent=item.logo_percent, width_cm=plan.logo.width, height_cm=plan.logo.height,
                          centre_cm=sample.column_x, top_cm=plan.top) if plan.logo.png is not None else None,
                source_fingerprint=plan.document.fingerprint,
                candidate_id=plan.candidate_id, candidate_count=plan.candidate_count, rank=item.layout_rank,
                score=list(plan.score), aligned=plan.document.aligned, issues=list(plan.document.issues), review_copy=list(plan.document.review_copy),
                hint_count=plan.document.hint_count, hint_rejections=list(plan.document.hint_rejections),
                offer_count=len(plan.document.offers), groups=[asdict(g) for g in plan.document.groups],
                pairs=[dict(cn=cn,en=en,owner_id=owner) for (cn,en),owner in zip(plan.pairs,plan.owners)],
                logo_color=plan.logo_color, logo_color_reason=plan.logo_color_reason,
                lines=lines, copy_top_cm=plan.copy_top, page_size_cm=[sample.page_width,sample.page_height],
                bounds_cm=[sample.column_x-sample.copy_width/2,sample.top_limit,sample.copy_width,sample.bottom_limit-sample.top_limit])


CHECK_LABELS = {  # page_checks, for people (in the page's language)
    "review": gettext_lazy("Needs adjustment before printing"),
    "bilingual": gettext_lazy("Chinese and English need checking"),
    "broken": gettext_lazy("A line breaks in the preview"),
    "small": gettext_lazy("Smallest font size"), "long": gettext_lazy("An item over two lines"),
    "orphan": gettext_lazy("A lone character at a line end"), "scope": gettext_lazy("Scope better on its own line"),
    "two": gettext_lazy("Two offers in one item"), "sparse": gettext_lazy("Page looks empty"),
}
SPARSE_SHARE = 0.35  # logo + copy filling less than this share of the room: emptier than any of Retail's POPs (39% at least)


def page_checks(pairs, fit, spec, fill=1.0):
    """What a page should be looked at for (system design 8.2), measured, not judged by eye:
    - small: the copy only fits at the smallest size (24 pt): too much copy for the page;
    - long: an item runs over more than two lines;
    - orphan: a wrapped line ends with one or two characters on a line of their own;
    - scope: the scope should be on a line of its own (copy rule R2: 精选商品 / 2件折上9折 / 3件折上8.5折);
    - two: an item holds two offers (满10,000元减2,000元再送限量礼盒): better as two items;
    - sparse: logo + several offers fill less than SPARSE_SHARE of the room they have.
    A page that doesn't fit at all is already marked overflow."""
    notes = []
    if not fit.overflow and fit.cn_pt <= spec.cn_floor_pt:
        notes.append("small")
    if any(len(block.cn_lines) > 2 for block in fit.blocks if block.role != NOTE):
        notes.append("long")
    if any(len(block.cn_lines) > 1 and len(_TEXT_ONLY.sub("", block.cn_lines[-1])) <= 2 for block in fit.blocks):
        notes.append("orphan")
    if scope_on_own_line(pairs):
        notes.append("scope")
    if any(two_offers(block.cn_text) for block in fit.blocks if block.role in (HERO, BODY)):
        notes.append("two")
    offers = sum(1 for block in fit.blocks if block.role in (HERO, BODY))
    if not fit.overflow and fill < SPARSE_SHARE and offers > 1:  # a single offer is already as big as it may go
        notes.append("sparse")
    return notes


def _copy_color_mapping(source, target):
    # add_slide creates a fresh masterClrMapping, losing a sample's text/background swap.
    existing = target._element.find(qn("p:clrMapOvr"))
    if existing is not None:
        target._element.remove(existing)
    mapping = source._element.find(qn("p:clrMapOvr"))
    if mapping is not None:
        target._element.insert(1, deepcopy(mapping))  # after cSld


def copy_page(prs, source):
    """An unchanged copy of one of the template's own pages (a finished POP), appended to the deck."""
    slide = prs.slides.add_slide(source.slide_layout)
    _copy_color_mapping(source, slide)
    for placeholder in list(slide.placeholders):
        placeholder._element.getparent().remove(placeholder._element)
    background = source._element.cSld.find(qn("p:bg"))
    if background is not None:
        slide._element.cSld.insert(0, _clone(background, source.part, slide.part))
    for element in source.shapes._spTree.iterchildren():
        if element.tag in layout.SHAPE_TAGS:
            slide.shapes._spTree.insert_element_before(_clone(element, source.part, slide.part, keep_markers=True), "p:extLst")
    return slide


def label(slide, text):
    """A small grey caption at the top left: comparison decks say which slide is which."""
    box = slide.shapes.add_textbox(Cm(0.4), Cm(0.3), Cm(12), Cm(0.8))
    box.name = "对照说明"
    run = box.text_frame.paragraphs[0].add_run()
    run.text = text
    run.font.size = Pt(10)
    run.font.color.rgb = RGBColor(0x88, 0x88, 0x88)


def _drop_slides(prs, slide_ids):
    for slide_id in slide_ids:  # the template's own pages are samples, not output
        prs.part.drop_rel(slide_id.rId)
        prs.slides._sldIdLst.remove(slide_id)


def logo_size(sample, aspect, scale=1.0):
    """Template and brand reference in cm, before measuring this page's copy and whitespace."""
    base = sample.logo
    width, height = math.sqrt(base.area_cm2 * aspect), math.sqrt(base.area_cm2 / aspect)
    if width > base.max_width:
        width, height = base.max_width, base.max_width / aspect
    if height > base.max_height:
        width, height = base.max_height * aspect, base.max_height
    width, height = width * scale, height * scale
    if width > sample.copy_width:
        width, height = sample.copy_width, sample.copy_width / aspect
    return width, height


def _logo(item, sample):
    mask = None
    if item.logo_path:
        try:
            mask = logo_mask(item.logo_path)
        except LogoError:  # a broken logo file: the brand name stands in, the page is flagged
            mask = None
    if mask is not None and mask.getbbox():
        width, height = logo_size(sample, mask.width / mask.height, item.logo_scale)
        return _Logo(width, height, auto_width_cm=width), mask
    # No logo: the brand name in capitals, as big as fits a logo's room.
    spec, base = sample.spec, sample.logo
    width = min(sample.copy_width, base.max_width)
    size, lines = fit_text(item.brand_name.upper(), width, min(base.max_height, math.sqrt(base.area_cm2)), spec, sample.en.bold)
    return _Logo(width, len(lines) * line_height_cm(size, spec), lines=tuple(lines), size_pt=size), None


def _put_logo(slide, sample, logo, top, brand_name, anchor, color):
    left = sample.column_x - logo.width / 2
    if logo.png is not None:
        picture = slide.shapes.add_picture(io.BytesIO(logo.png), Cm(left), Cm(top), Cm(logo.width), Cm(logo.height))
        picture.name = f"Logo {brand_name}"
        anchor.addprevious(picture._element)
        return
    shape = slide.shapes.add_textbox(Cm(left), Cm(top), Cm(logo.width), Cm(logo.height))
    shape.name = f"品牌名 {brand_name}"
    frame = shape.text_frame
    frame.word_wrap, frame.auto_size, frame.vertical_anchor = True, MSO_AUTO_SIZE.NONE, MSO_ANCHOR.TOP
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    for index, line in enumerate(logo.lines):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.alignment = PP_ALIGN.CENTER
        paragraph.line_spacing = Pt(logo.size_pt * sample.spec.line_spacing)
        run = paragraph.add_run()
        run.text = line
        props = _run_properties(sample.en.run, logo.size_pt, color)
        props.set("spc", "0")  # brand-name fallback is measured without offer-copy tracking
        run._r.insert(0, props)
    anchor.addprevious(shape._element)


def _copy_sample(sample, slide):
    """Background and every shape of the sample page except its sample logo and copy. Returns
    {"logo": anchor, "copy": anchor}: placeholders in the layer order where those were."""
    source, target = sample.slide, slide
    _copy_color_mapping(source, target)
    background = source._element.cSld.find(qn("p:bg"))
    if background is not None:
        target._element.cSld.insert(0, _clone(background, source.part, target.part))
    roles = {"logo": [sample.logo.element], "copy": list(sample.copy)}
    dropped = set(sample.dropped) | {el for el in source._element.iter(qn("p:sp"))
                                if layout._shape_text(el).strip() in {"中文占位符号", "Terms and Conditions Terms and Conditions"}}
    tree = target.shapes._spTree
    anchors = {}
    for element in source.shapes._spTree.iterchildren():
        if element.tag not in layout.SHAPE_TAGS:
            continue
        inside = [el for el in dropped if el is not element and layout._is_inside(el, element)]
        if not any(el is element for el in dropped) and not layout.is_marker(element):
            tree.insert_element_before(_clone(element, source.part, target.part, inside), "p:extLst")
        for role, members in roles.items():
            if role not in anchors and any(el is element or layout._is_inside(el, element) for el in members):
                anchors[role] = etree.Comment(f"pop {role}")
                tree.insert_element_before(anchors[role], "p:extLst")
    for role in roles:  # not on the page's top level: on top of everything
        if role not in anchors:
            anchors[role] = etree.Comment(f"pop {role}")
            tree.insert_element_before(anchors[role], "p:extLst")
    return anchors


def _clone(element, source_part, target_part, leave_out=(), keep_markers=False):
    """Deep copy of a slide element without the shapes in `leave_out` (the sample logo or copy may
    sit in a group) and without named markers.

    Pictures and media are shared with the new slide, external links are kept. Add-in tags
    (custDataLst) are left out: PowerPoint can't open a deck whose slides share them, and they
    don't print. Links to other pages are left out too: those pages aren't in the output.
    """
    paths = [_path(el, element) for el in leave_out]
    clone = deepcopy(element)
    for nested in [_follow(clone, path) for path in paths]:
        nested.getparent().remove(nested)
    for nested in [el for el in clone.iter(*layout.SHAPE_TAGS) if el is not clone and layout.is_marker(el) and not keep_markers]:
        nested.getparent().remove(nested)
    for tags in list(clone.iter(qn("p:custDataLst"))):
        tags.getparent().remove(tags)
    for node in list(clone.iter()):
        for key, value in list(node.attrib.items()):
            if not key.startswith(R_NAMESPACE):
                continue
            rel = source_part.rels[value]
            if rel.is_external:
                node.set(key, target_part.relate_to(rel.target_ref, rel.reltype, is_external=True))
            elif rel.reltype in SHAREABLE:
                node.set(key, target_part.relate_to(rel.target_part, rel.reltype))
            elif node.tag in LINKS:
                node.getparent().remove(node)
            else:
                name = layout._name(element) if element.tag in layout.SHAPE_TAGS else "背景"
                raise PopError(f"样张上的「{name}」含有 POP 不支持的内容（{rel.reltype.rsplit('/', 1)[-1]}），请在 PowerPoint 里把它转成图片")
    return clone


def _path(element, root):
    """Child indexes leading from `root` down to `element`."""
    path = []
    while element is not root:
        parent = element.getparent()
        path.append(parent.index(element))
        element = parent
    return path[::-1]


def _follow(root, path):
    for index in path:
        root = root[index]
    return root


def _add_copy(slide, sample, fit, top, anchor):
    """All the copy in one text box made from the sample's own, so it keeps the template's text styles."""
    spec = sample.spec
    shape = _clone(sample.cn.shape, sample.slide.part, slide.part)
    _place(shape, sample.column_x - sample.copy_width / 2, top, sample.copy_width, max(sample.bottom_limit - top, fit.height_cm))
    names = shape[0].find(qn("p:cNvPr"))
    names.set("id", str(_next_id(slide)))
    names.set("name", "POP 文案")
    body = shape.find(qn("p:txBody"))
    _plain_body(body.find(qn("a:bodyPr")))
    for paragraph in body.findall(qn("a:p")):
        body.remove(paragraph)
    lst = body.find(qn("a:lstStyle"))
    if lst is not None:
        body.remove(lst)
    body.insert(1, body.makeelement(qn("a:lstStyle"), {}))
    for index, block in enumerate(fit.blocks):
        space = space_before(fit.blocks, index, spec)
        cn_sample, en_sample = sample.level_texts(BODY if block.role == NOTE else block.role)  # each level keeps its own look (a bold hero line)
        for number, line in enumerate(block.cn_lines):
            body.append(_paragraph(cn_sample, line, block.cn_pt, spec, space if number == 0 else 0.0))
        for number, line in enumerate(block.en_lines):
            body.append(_paragraph(en_sample, line, block.en_pt, spec, spec.inner_gap_cm if number == 0 else 0.0))
    if not fit.blocks:
        body.append(body.makeelement(qn("a:p"), {}))  # a text body needs a paragraph
    anchor.addprevious(shape)


def _place(shape, left, top, width, height):
    properties = shape.find(qn("p:spPr"))
    xfrm = properties.find(qn("a:xfrm"))
    if xfrm is None:
        xfrm = properties.makeelement(qn("a:xfrm"), {})
        properties.insert(0, xfrm)
    for child in list(xfrm):
        xfrm.remove(child)
    xfrm.append(xfrm.makeelement(qn("a:off"), {"x": str(round(Cm(left))), "y": str(round(Cm(top)))}))
    xfrm.append(xfrm.makeelement(qn("a:ext"), {"cx": str(round(Cm(width))), "cy": str(round(Cm(height)))}))
    # The sample box may carry an outline or fill to show Retail where it is; the output has neither.
    for child in list(properties):
        if child.tag in {qn(tag) for tag in FILLS} or child.tag == qn("a:ln"):
            properties.remove(child)
    position = 1 + (properties.find(qn("a:prstGeom")) is not None or properties.find(qn("a:custGeom")) is not None)
    properties.insert(position, properties.makeelement(qn("a:noFill"), {}))
    line = properties.makeelement(qn("a:ln"), {})
    line.append(line.makeelement(qn("a:noFill"), {}))
    properties.insert(position + 1, line)


def _plain_body(body_pr):
    """No insets, no autofit, top-anchored: the box measures exactly what textfit measured."""
    for name in ("lIns", "tIns", "rIns", "bIns"):
        body_pr.set(name, "0")
    body_pr.set("wrap", "square")
    body_pr.set("anchor", "t")
    for child in list(body_pr):
        if child.tag in {qn(tag) for tag in AUTOFITS}:
            body_pr.remove(child)
    body_pr.insert(0, body_pr.makeelement(qn("a:noAutofit"), {}))


def _paragraph(sample_text, line, size_pt, spec, space_before_cm):
    paragraph = deepcopy(sample_text.paragraph)
    for child in list(paragraph):
        if child.tag != qn("a:pPr"):
            paragraph.remove(child)
    properties = paragraph.find(qn("a:pPr"))
    if properties is None:
        properties = paragraph.makeelement(qn("a:pPr"), {})
        paragraph.insert(0, properties)
    # Generated POPs are unbulleted, without hanging/list indents; the measured width is the box.
    for name in ("marL", "marR", "indent"):
        properties.set(name, "0")
    for child in list(properties):
        if child.tag in {qn("a:" + tag) for tag in ("lnSpc", "spcBef", "spcAft", "buNone", "buAutoNum", "buChar", "buBlip")}:
            properties.remove(child)
    spacing = [("a:lnSpc", size_pt * spec.line_spacing), ("a:spcBef", space_before_cm / CM_PER_PT), ("a:spcAft", 0)]
    for position, (tag, points) in enumerate(spacing):  # exact points, so heights match textfit
        element = properties.makeelement(qn(tag), {})
        element.append(element.makeelement(qn("a:spcPts"), {"val": str(round(points * 100))}))
        properties.insert(position, element)
    before = properties.find(qn("a:tabLst"))
    if before is None:
        before = properties.find(qn("a:defRPr"))
    bullet = properties.makeelement(qn("a:buNone"), {})
    properties.insert(properties.index(before) if before is not None else len(properties), bullet)
    run = paragraph.makeelement(qn("a:r"), {})
    run.append(_run_properties(sample_text.run, size_pt))
    text = run.makeelement(qn("a:t"), {})
    text.text = line
    run.append(text)
    paragraph.append(run)
    return paragraph


def _run_properties(sample_run, size_pt, color=None):
    source = sample_run.find(qn("a:rPr"))
    properties = deepcopy(source) if source is not None else sample_run.makeelement(qn("a:rPr"), {})
    properties.set("sz", str(round(size_pt * 100)))
    for link in properties.findall(qn("a:hlinkClick")) + properties.findall(qn("a:hlinkMouseOver")):
        properties.remove(link)  # its relationship belongs to the sample page
    if color:
        for child in list(properties):
            if child.tag in {qn(tag) for tag in FILLS}:
                properties.remove(child)
        fill = properties.makeelement(qn("a:solidFill"), {})
        fill.append(fill.makeelement(qn("a:srgbClr"), {"val": color}))
        properties.insert(1 if properties.find(qn("a:ln")) is not None else 0, fill)
    return properties


def _next_id(slide):
    ids = [int(el.get("id")) for el in slide._element.iter(qn("p:cNvPr")) if el.get("id", "").isdigit()]
    return max(ids, default=0) + 1
