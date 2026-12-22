"""The trial pages a template is checked with before it is enabled (system design 8.1): the sample
page's own copy and logo first ("does it look like my design?"), then the same 8 hard cases for
every template, with made-up brands and sample logos (a wide and a square one in turn), so
templates can be compared. No real brand or price goes into the hard cases."""

import io
from dataclasses import dataclass, replace

from django.conf import settings
from PIL import Image, ImageDraw, ImageFont

from apps.pop import layout
from apps.pop.generator import Page

# (what the case is about, brand, Chinese, English, logo)
CASES = [
    ("单个短折扣", "SAMPLE WIDE", "全场7折起", "ALL ITEMS UP TO 30% OFF", "wide"),
    ("范围加三档", "SAMPLE SQUARE", "精选商品，2件9折，3件8折，4件7折",
     "SELECTED ITEMS, BUY 2 GET 10% OFF, BUY 3 GET 20% OFF, BUY 4 GET 30% OFF", "square"),
    ("五档并列", "SAMPLE WIDE", "精选商品，2件9折，3件8折，4件7折，5件6折，6件5折",
     "SELECTED ITEMS, BUY 2 GET 10% OFF, BUY 3 GET 20% OFF, BUY 4 GET 30% OFF, BUY 5 GET 40% OFF, BUY 6 GET 50% OFF",
     "wide"),
    ("长短不一", "SAMPLE SQUARE", "满1,000元减100元，满5,000元减800元，满10,000元减2,000元再送限量礼盒",
     "SPEND 1,000 RMB SAVE 100 RMB, SPEND 5,000 RMB SAVE 800 RMB, SPEND 10,000 RMB SAVE 2,000 RMB AND GET A LIMITED GIFT BOX",
     "square"),
    ("括号限定", "SAMPLE WIDE", "精选商品（仅iPhone 15/iPhone 16系列），2件6.5折，3件6折",
     "SELECTED ITEMS FOR IPHONE 15/IPHONE 16 SERIES, BUY 2 GET 35% OFF, BUY 3 GET 40% OFF", "wide"),
    ("总述加范围", "SAMPLE SQUARE", "以下折扣任选其一：精选商品，2件折上9折，满2,000元减200元",
     "CHOOSE ONE OF THE FOLLOWING OFFERS: SELECTED ITEMS, BUY 2 GET EXTRA 10% OFF, SPEND 2,000 RMB SAVE 200 RMB", "square"),
    ("一项很长的赠品", "SAMPLE WIDE", "实付满3,300元赠限量版丝巾或羊毛帽子1件（数量有限，送完即止）",
     "SPEND 3,300 RMB AND GET A FREE LIMITED EDITION SILK SCARF OR WOOL HAT", "wide"),
    ("没有 Logo 的长品牌名", "SAMPLE BRAND WITH A LONG NAME", "精选商品3折起，2件折上9折",
     "SELECTED ITEMS UP TO 70% OFF, BUY 2 GET EXTRA 10% OFF", None),
]


def _logo(shape):
    font_path, index = settings.POP_MEASURE_FONTS["latin_bold"]
    if shape == "wide":
        image = Image.new("RGB", (900, 220), "white")
        ImageDraw.Draw(image).text((450, 110), "BRAND", fill="black", anchor="mm", font=ImageFont.truetype(font_path, 180, index=index))
    else:
        image = Image.new("RGBA", (500, 500), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.ellipse((20, 20, 480, 480), fill=(120, 30, 30, 255))
        draw.text((250, 250), "B", fill=(0, 0, 0, 0), anchor="mm", font=ImageFont.truetype(font_path, 300, index=index))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)
    return buffer


SAMPLE_CASE = "样张文案"


@dataclass
class Trial:
    case: str  # what the page is about
    cn: str
    en: str
    logo: str  # "wide", "square", "sample" (the sample's own) or "" (none: the brand name stands in)
    page: Page


def trials(sample=None):
    """The trial pages, each with a fresh logo: with `sample` (layout.inspect), its own copy first."""
    found = []
    if sample is not None:
        pairs = [(_text(item.text or layout._paragraph_text(item.cn.paragraph)),
                  _text(layout._paragraph_text(item.en.paragraph)) if item.en else "") for item in sample.items]
        pairs = [(cn, en) for cn, en in pairs if cn]
        if pairs:
            # The sample's own logo; a vector logo (no picture of it): the wide sample logo stands in.
            logo, kind = (io.BytesIO(sample.logo_png), "sample") if sample.logo_png else (_logo("wide"), "wide")
            cn, en = "，".join(cn for cn, _ in pairs), ", ".join(en for _, en in pairs if en)
            found.append(Trial(SAMPLE_CASE, cn, en, kind, Page("SAMPLE", cn, en, logo, items=pairs)))
    for case, brand, cn, en, logo in CASES:
        found.append(Trial(case, cn, en, logo or "", Page(brand, cn, en, _logo(logo) if logo else None)))
    return found


def _text(value):
    return " ".join(value.split())


def pages():
    """The hard cases alone (no sample): the test at upload."""
    return [trial.page for trial in trials()]


def apply_winners(cases, rows, usable):
    """Stored actual trial winners are reused only for the same case/copy/configuration."""
    if not usable:
        return cases
    selected=[]
    for case,row in zip(cases,rows):
        rank=row.get("candidate_rank",0) if (row.get("case"),row.get("cn"),row.get("en"))==(case.case,case.cn,case.en) else 0
        selected.append(replace(case,page=replace(case.page,layout_rank=rank)))
    return selected+cases[len(selected):]
