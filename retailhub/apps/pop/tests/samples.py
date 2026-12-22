"""Small POP templates built in the tests, the way Retail would set one up in PowerPoint."""

import io

from django.conf import settings
from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.opc.package import Part
from pptx.opc.packuri import PackURI
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Cm, Pt

VILLAGE_A4 = settings.BASE_DIR / "pop_templates" / "village_a4.pptx"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"


def png(size=(400, 100), color="navy", mode="RGB"):
    buffer = io.BytesIO()
    Image.new(mode, size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def wordmark(size=(400, 100), margin=50, color=(0, 0, 0, 255)):
    """A logo-like picture: strokes of one colour on transparency, with a blank margin around them."""
    image = Image.new("RGBA", (size[0] + 2 * margin, size[1] + 2 * margin), (0, 0, 0, 0))
    for left in range(0, size[0], 40):
        image.paste(color, (margin + left, margin, margin + left + 24, margin + size[1]))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _brightness(picture, bright):
    """PowerPoint's Picture Format > Corrections > Brightness: -100% black, +100% white."""
    blip = picture._element.find(f".//{qn('a:blip')}")
    blip.append(blip.makeelement(qn("a:lum"), {"bright": str(bright)}))


def _text(frame, lines):
    """lines: (text, size_pt, bold, colour, latin font)."""
    frame.word_wrap = True
    for index, (text, size, bold, color, font) in enumerate(lines):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.alignment = PP_ALIGN.CENTER
        run = paragraph.add_run()
        run.text = text
        run.font.size, run.font.bold, run.font.name = Pt(size), bold, font
        run.font.color.rgb = RGBColor.from_string(color)
        rpr = run._r.get_or_add_rPr()
        rpr.append(rpr.makeelement(qn("a:ea"), {"typeface": "Noto Sans SC Regular"}))


CN = ("全场7折起", 40, False, "112233", "Noto Sans SC Regular")
EN = ("ALL ITEMS UP TO 30% OFF", 16, False, "112233", "BrownStd")


def make_template(
    *, logo=(6.0, 4.0, 9.0, 4.0), copy=(2.0, 9.0, 17.0, 14.0), lines=(CN, EN), grouped=False, names=("LOGO", "文案"),
    decoration=True, autofit=False, pages=1, logo_picture=False, tags=False, chart=False, logo_effect=None,
    title=None, small_print=False, second_logo=None, logo_color=(0, 0, 0, 255), backgrounds=None, variants=None,
):
    """Template bytes: pages that each carry a sample logo and sample copy, plus a decoration picture
    and a terms line near the bottom.

    - names: what the logo and the copy are called; None leaves PowerPoint's own names, as Retail
      would, so they must be found by the rules (the logo is then a picture);
    - logo_picture: the logo is a sample logo picture (one colour, with a blank margin) instead of a
      LOGO rectangle; logo_effect "black" / "white" adds PowerPoint's brightness -100% / +100%;
    - grouped: the copy is a group whose members use their own, halved coordinates;
    - title: (left, top, width, height) of a colourful title picture; second_logo: another
      one-colour picture above the copy; small_print: a 10 pt line 8 cm under the copy's top;
    - tags: add-in tags on the terms line (as PowerPoint add-ins leave them); chart: a chart;
    - backgrounds: one colour per page for a full-page background picture (pages of one colour
      are one design); variants: per page, a dict overriding logo and/or lines (finished POPs).
    """
    found = names is None
    names = names or ("图片 1", "文本框 2")
    prs = Presentation()
    prs.slide_width, prs.slide_height = Cm(21), Cm(29.7)
    base_logo, base_lines = logo, lines
    for number in range(pages):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        variant = (variants or [{}] * pages)[number]
        logo, lines = variant.get("logo", base_logo), variant.get("lines", base_lines)
        if backgrounds:
            fill = io.BytesIO(png((210, 297), backgrounds[number]))
            slide.shapes.add_picture(fill, 0, 0, prs.slide_width, prs.slide_height).name = "背景"
        if decoration:
            picture = slide.shapes.add_picture(io.BytesIO(png((100, 100), "red")), Cm(1), Cm(26), Cm(2), Cm(2))
            picture.name = "装饰"
            terms = slide.shapes.add_textbox(Cm(4), Cm(27), Cm(13), Cm(1))
            terms.name = "条款"
            terms.text_frame.text = "Terms apply"
            if tags:
                _add_tags(slide, terms)
        if chart:
            data = CategoryChartData()
            data.categories, _ = ["A"], data.add_series("S", [1])
            slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Cm(1), Cm(1), Cm(4), Cm(3), data).name = "图表 1"
        if title:
            stripes = Image.new("RGB", (300, 60), "white")
            for index, color in enumerate(("red", "orange", "purple", "green", "blue", "magenta")):
                stripes.paste(color, (index * 50, 0, index * 50 + 50, 60))
            buffer = io.BytesIO()
            stripes.save(buffer, format="PNG")
            slide.shapes.add_picture(buffer, *(Cm(v) for v in title)).name = "活动标题"
        if second_logo:
            slide.shapes.add_picture(io.BytesIO(wordmark((200, 100), 10)), *(Cm(v) for v in second_logo)).name = "图片 9"
        if logo_picture or found:
            area = slide.shapes.add_picture(io.BytesIO(wordmark(color=logo_color)), *(Cm(v) for v in logo))
            if logo_effect:
                _brightness(area, -100000 if logo_effect == "black" else 100000)
        else:
            area = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *(Cm(v) for v in logo))
        area.name = names[0]
        left, top, width, height = copy
        if grouped:
            group = slide.shapes.add_group_shape()
            group.name = names[1]
            # Members laid out at twice the size; the group then scales them by half onto the slide.
            for index, line in enumerate(lines):
                box = group.shapes.add_textbox(Cm(0), Cm(index * 4), Cm(width * 2), Cm(3))
                box.name = f"文本框 {index + 10}"
                _text(box.text_frame, [line])
            _scale_group(group, Cm(left), Cm(top), 0.5)
        else:
            box = slide.shapes.add_textbox(*(Cm(v) for v in copy))
            box.name = names[1]
            _text(box.text_frame, lines)
            box.text_frame.auto_size = MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT if autofit else MSO_AUTO_SIZE.NONE
        if small_print:
            terms = slide.shapes.add_textbox(Cm(left), Cm(top + 8.0), Cm(width), Cm(0.6))
            terms.name = "小字"
            _text(terms.text_frame, [("活动最终解释权归本店所有，满1,000元起", 10, False, "666666", "Noto Sans SC Regular")])
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


def _add_tags(slide, shape):
    part = Part(
        PackURI(f"/ppt/tags/tag{slide.slide_id}.xml"), "application/vnd.openxmlformats-officedocument.presentationml.tags+xml",
        slide.part.package, blob=f'<p:tagLst xmlns:p="{_P}"><p:tag name="ADDIN" val="1"/></p:tagLst>'.encode(),
    )
    rel_id = slide.part.relate_to(part, RT.TAGS)
    holder = shape._element.nvSpPr.nvPr
    tags = holder.makeelement(qn("p:custDataLst"), {})
    tags.append(tags.makeelement(qn("p:tags"), {qn("r:id"): rel_id}))
    holder.append(tags)


def _scale_group(group, left, top, factor):
    xfrm = group._element.grpSpPr.find(qn("a:xfrm"))
    ch_ext = xfrm.find(qn("a:chExt"))
    xfrm.find(qn("a:off")).set("x", str(left))
    xfrm.find(qn("a:off")).set("y", str(top))
    xfrm.find(qn("a:ext")).set("cx", str(round(int(ch_ext.get("cx")) * factor)))
    xfrm.find(qn("a:ext")).set("cy", str(round(int(ch_ext.get("cy")) * factor)))
