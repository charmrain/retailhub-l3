"""Re-lay finished POPs with what was learned from them (system design 8.1): each page's own
logo and copy, laid out by the template, next to the original, and how far apart they are.
Retail sees from this whether the template does what their designers do, and can leave a
page that doesn't fit the pattern out of the learning."""

import io

from PIL import Image
from pptx import Presentation
from pptx.oxml.ns import qn

from apps.pop import generator, layout
from apps.pop.generator import Page

FLAG_AREA, FLAG_SIZE, FLAG_POSITION_CM = 0.20, 0.10, 1.0  # differences that are flagged


def compare(template_file, pages, base_page, learned, out=None):
    """[deviation, ...] for `pages` re-laid on the template; with `out`, also the comparison deck:
    each original page followed by its re-layout."""
    prs = Presentation(template_file)
    sample = generator.template_sample(prs, base_page, learned)
    originals = list(prs.slides._sldIdLst)
    sources = list(prs.slides)
    rows = []
    for number in pages:
        reading = layout.inspect(prs, number)
        vector = reading.logo_png is None and reading.logo.element.find(qn("p:blipFill")) is not None
        logo = io.BytesIO(reading.logo_png or _stand_in(reading.logo.visible)) if reading.logo_png or vector else None
        page = Page(f"第 {number} 页", "", "", logo, items=[item.pair for item in reading.items])
        if out is not None:
            generator.label(generator.copy_page(prs, sources[number - 1]), f"原稿 · 第 {number} 页")
        result, slide = generator.add_page(prs, sample, page)
        if vector:
            _put_original(reading, sources[number - 1], slide, page.brand_name)
        if out is not None:
            generator.label(slide, f"系统重排 · 第 {number} 页")
        rows.append(deviation(number, reading, result))
    if out is not None:
        generator._drop_slides(prs, originals)
        prs.save(out)
    return rows


def deviation(number, reading, result):
    """How the re-layout differs from the original page: logo area (share), the largest item size
    difference (share), and where logo + copy start (cm)."""
    sizes = [
        abs(cn_pt - item.cn.size_pt) / item.cn.size_pt
        for item, (_, cn_pt, _) in zip(reading.items, result.sizes) if item.cn.size_pt
    ]
    notes = []
    area = None
    if not result.logo_missing and reading.logo.area_cm2:
        area = result.logo_width_cm * result.logo_height_cm / reading.logo.area_cm2 - 1
    if reading.logo_png is None:
        notes.append("原稿的 Logo 是矢量图，按外框比较大小")
    size = max(sizes) if sizes else 0.0
    position = result.top_cm - reading.logo.visible.top
    flagged = (area is not None and abs(area) > FLAG_AREA) or size > FLAG_SIZE or abs(position) > FLAG_POSITION_CM
    return {
        "page": number, "logo_area": round(area, 3) if area is not None else None, "size": round(size, 3),
        "position_cm": round(position, 2), "flag": flagged, "notes": notes,
    }


def _stand_in(visible):
    """A plain block of the original logo's proportions, for vector art Pillow can't draw: the
    template sizes and places it like any logo, then the original picture takes its frame."""
    width = 600
    image = Image.new("RGBA", (width, max(1, round(width * visible.height / visible.width))), (0, 0, 0, 255))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def _put_original(reading, source, slide, brand_name):
    """The original vector logo in the stand-in's frame (its crop kept)."""
    name = f"Logo {brand_name}"
    picture = next(el for el in slide.shapes._spTree.iter(qn("p:pic")) if layout._name(el) == name)
    fill = generator._clone(reading.logo.element.find(qn("p:blipFill")), source.part, slide.part)
    picture.replace(picture.find(qn("p:blipFill")), fill)
