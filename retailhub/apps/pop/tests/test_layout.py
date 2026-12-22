import io

import pytest
from pptx import Presentation
from pptx.oxml.ns import qn
from pptx.util import Cm

from apps.pop import layout
from apps.pop.errors import PopError
from apps.pop.tests.samples import CN, EN, VILLAGE_A4, _text, make_template, wordmark

HEADING = ("精选商品", 40, False, "112233", "Noto Sans SC Regular")
HEADING_EN = ("SELECTED ITEMS", 16, False, "112233", "BrownStd")


def read(data, page=None):
    return layout.read(io.BytesIO(data), page)


def test_the_bundled_template_reads_as_it_was_designed():
    sample = layout.read(VILLAGE_A4)

    assert (sample.page, sample.found) == (1, False)  # its LOGO and 文案 are named
    assert sample.logo.describe() == {
        "name": "LOGO", "kind": "矩形", "visible": [6.0, 6.5, 9.0, 4.0], "area_cm2": 18.0, "max": [9.0, 4.0],
        "color": "000000", "color_source": "默认黑色",
    }
    assert (sample.column_x, sample.copy_width) == (10.5, 16.0)
    assert (sample.top_limit, sample.bottom_limit) == (pytest.approx(2.5), pytest.approx(23.0))
    assert sample.centre_y / sample.page_height == pytest.approx(0.39, abs=0.01)  # where Retail's POPs put logo + copy
    assert round(sample.gap_cm, 2) == 1.1
    assert sample.cn.describe() == {"font": "Noto Sans SC Regular", "size_pt": 44.0, "bold": False, "color": "34501E"}
    assert sample.en.describe() == {"font": "BrownStd", "size_pt": 20.0, "bold": False, "color": "34501E"}
    assert (sample.spec.cn_max_pt, round(sample.spec.en_ratio, 2)) == (44, 0.45)
    assert sample.warnings == []


def test_logo_and_copy_are_found_without_renaming_anything():
    sample = read(make_template(names=None))

    assert sample.found
    assert layout._name(sample.logo.element) == "图片 1"
    assert [layout._name(el) for el in sample.copy] == ["文本框 2"]
    # The sample logo's blank margin isn't logo: its visible part sets the size every logo gets.
    assert sample.logo.visible.rounded() == [6.9, 5.0, 6.91, 2.0]
    assert sample.logo.area_cm2 == pytest.approx(6.912 * 2.0)
    assert (sample.logo.color, sample.logo.color_source) == ("000000", "示例 Logo 是黑色")
    assert sample.copy_width == pytest.approx(17.0)
    assert sample.gap_cm == pytest.approx(9.0 - 7.0)
    # Found copy may reach down to 82% of the page; the decoration at the bottom stays clear.
    assert (sample.top_limit, sample.bottom_limit) == (pytest.approx(2.5), pytest.approx(0.82 * 29.7))
    assert sample.warnings == []


@pytest.mark.parametrize("effect, colour, source", [
    ("white", "FFFFFF", "PowerPoint 亮度 +100%"),
    ("black", "000000", "PowerPoint 亮度 -100%"),
])
def test_powerpoints_brightness_effect_sets_the_logo_colour(effect, colour, source):
    sample = read(make_template(names=None, logo_effect=effect))
    assert (sample.logo.color, sample.logo.color_source) == (colour, source)


def test_a_coloured_sample_logo_still_gives_black_logos():
    sample = read(make_template(names=None, logo_color=(52, 80, 30, 255)))  # Retail's A4 sample logo is green
    assert sample.logo.color == "000000"
    assert "POP 规则" in sample.logo.color_source


def test_headings_join_the_copy_and_small_print_stays():
    sample = read(make_template(names=None, lines=[HEADING, HEADING_EN, CN, EN], small_print=True))

    assert layout._paragraph_text(sample.level_texts("heading")[0].paragraph) == "精选商品"  # a heading level
    assert layout._paragraph_text(sample.cn.paragraph) == "全场7折起"  # the body
    assert [layout._name(el) for el in sample.copy] == ["文本框 2"]
    assert sample.bottom_limit == pytest.approx(9.0 + 8.0 - 0.3)  # the 10 pt line under the copy stays clear


def test_a_title_above_the_logo_is_kept_clear_of():
    sample = read(make_template(names=None, title=(3.0, 0.5, 15.0, 2.5)))

    assert layout._name(sample.logo.element) == "图片 1"  # the colourful title isn't taken for the logo
    assert sample.top_limit == pytest.approx(3.0 + 0.3)


def test_another_logo_like_picture_gets_a_hint():
    sample = read(make_template(names=None, second_logo=(8.0, 0.5, 5.0, 2.0)))

    assert layout._name(sample.logo.element) == "图片 1"  # the one nearest the copy
    assert any("「图片 9」" in warning for warning in sample.warnings)


def test_pages_without_offer_copy_or_a_logo_are_explained():
    with pytest.raises(PopError, match="找不到示例文案.*LOGO.*文案"):
        read(make_template(names=None, lines=[("欢迎光临", 40, False, "112233", "X"), ("WELCOME", 16, False, "112233", "X")]))
    with pytest.raises(PopError, match="在文案上方找不到示例 Logo"):
        read(make_template(names=None, logo=(6.0, 20.0, 9.0, 4.0)))


def test_a_named_group_is_read_in_slide_coordinates_and_the_topmost_texts_count():
    # English first in the group's own order, Chinese below it: the topmost of each language is used.
    sample = read(make_template(grouped=True, copy=(3.0, 10.0, 15.0, 0), lines=[EN, CN, ("满3件9折", 30, False, "445566", "X")]))

    assert (sample.column_x, sample.copy_width) == (pytest.approx(10.5), pytest.approx(15.0))
    assert sample.bottom_limit == pytest.approx(10.0 + 2 * 2 + 1.5)  # three members 4 cm apart, halved
    # 全场7折起 (40 pt) comes first and is bigger than the item after it (30 pt): the hero, over a 30 pt body.
    assert (sample.cn.size_pt, sample.cn.color) == (30, "445566")
    assert sample.level_texts("hero")[0].size_pt == 40
    assert sample.gap_cm == pytest.approx(10.0 - 8.0)


def test_a_found_group_of_copy_is_left_out_as_a_whole():
    sample = read(make_template(names=None, grouped=True, copy=(3.0, 10.0, 15.0, 0), lines=[CN, EN]))

    assert [el.tag for el in sample.copy] == [layout.qn("p:grpSp")]


def test_sample_copy_needs_both_languages():
    with pytest.raises(PopError, match="没有英文"):
        read(make_template(lines=[CN]))


def test_too_little_room_is_refused():
    with pytest.raises(PopError, match="地方太小"):
        read(make_template(copy=(2.0, 9.0, 3.0, 14.0)))


def test_not_a_pptx_is_refused():
    with pytest.raises(PopError, match="请上传 PowerPoint 的 .pptx 文件"):
        read(b"not a presentation")


def test_any_page_can_be_the_sample():
    data = make_template(names=None, pages=3)

    assert read(data, page=2).page == 2
    assert layout.survey(layout.open_presentation(io.BytesIO(data))) == [(1, ""), (2, ""), (3, "")]
    with pytest.raises(PopError, match="没有第 4 页"):
        read(data, page=4)


def test_doubtful_named_copy_boxes_are_flagged_but_accepted():
    assert any("根据文字调整形状大小" in warning for warning in read(make_template(autofit=True)).warnings)
    overflowing = read(make_template(copy=(2.0, 9.0, 17.0, 3.0), lines=[CN, EN, CN, EN, CN, EN, CN, EN]))
    assert any("示例文字超出了文案框" in warning for warning in overflowing.warnings)
    assert read(make_template()).warnings == []


def test_the_largest_chinese_paragraph_sets_the_size():
    small_heading = [("精选商品", 32, False, "112233", "X"), ("SELECTED ITEMS", 14, False, "112233", "X"),
                     ("2件折上9折", 40, False, "112233", "X"), ("BUY 2 GET EXTRA 10% OFF", 16, False, "112233", "X")]
    sample = read(make_template(names=None, lines=small_heading))

    assert (sample.cn.size_pt, sample.en.size_pt) == (40, 16)  # the items' size and their English, not the heading's


def test_terms_kept_inside_the_copys_group_are_kept_clear_of():
    lines = [CN, EN, ("活动最终解释权归本店所有，满1,000元起", 10, False, "666666", "X")]
    sample = read(make_template(names=None, grouped=True, copy=(3.0, 10.0, 15.0, 0), lines=lines))

    names = [layout._name(el) for el in sample.copy]
    assert names == ["文本框 10", "文本框 11"]  # the group also holds the terms: only the copy's own boxes go
    assert sample.bottom_limit == pytest.approx(10.0 + 2 * 2 - 0.3)  # the terms (third member, halved) stay clear



def line(text, size, color="112233"):
    return (text, size, False, color, "Noto Sans SC Regular" if layout._CJK.search(text) else "BrownStd")


@pytest.mark.parametrize("lines, hero, heading, body", [
    # Retail's template p1 / p10: a first offer bigger than the rest is the hero.
    ([line("全场2折起", 47.7), line("Up to 80% off", 23.2), line("单笔消费满3件，享额外9折", 30.95),
      line("Extra 10% off", 17.4), line("单笔消费满5件，享额外8折", 30.95), line("Extra 20% off", 17.4)],
     (47.7, 23.2), None, (30.9, 17.4)),
    # Example p1: a smaller heading above; two long items were shrunk, so the body is the larger size.
    ([line("精选商品", 32), line("SELECTED ITEMS", 14), line("2件折上9折", 40), line("BUY 2 GET EXTRA 10% OFF", 16),
      line("3件折上8.8折", 40), line("BUY 3", 16), line("折后消费满5,500元立减500元", 32), line("SPEND 5,500", 16),
      line("实付满3,300元赠丝巾或帽子1件", 32), line("SPEND 3,300", 16)],
     None, (32, 14), (40, 16)),
    # Template p12: all one size: no hero, the heading at body size.
    ([line("低至3折起", 66), line("UP TO 70% OFF", 20), line("精选商品", 66), line("SELECTED ITEMS", 20),
      line("2件折上9.5折", 66), line("BUY 2 GET EXTRA 5% OFF", 20)],
     None, (66, 20), (66, 20)),
    # Template p2: a heading (会员礼赠, no figures) bigger than the items.
    ([line("会员礼赠", 44), line("Member Gifts", 12), line("会员单笔实付满599元送环保袋一个", 24), line("Spend RMB 599", 12),
      line("满999元送门票一张", 24), line("Spend RMB 999", 12)],
     None, (44, 12), (24, 12)),
])
def test_three_size_levels_come_from_the_sample(lines, hero, heading, body):
    sample = read(make_template(names=None, lines=lines))
    levels = sample.describe_levels()

    def sizes(level):
        return (round(levels[level]["cn_pt"], 1), round(levels[level]["en_pt"], 1)) if levels[level] else None

    assert (sizes("hero"), sizes("heading"), sizes("body")) == (hero, heading, body)


def page_with(build):
    """Template bytes: one page with a sample logo picture, and the copy `build(slide)` puts on it
    in text boxes, as Retail's designers lay copy out by hand."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = Cm(21), Cm(29.7)
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_picture(io.BytesIO(wordmark()), Cm(6), Cm(3), Cm(9), Cm(4))
    build(slide)
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


def text_box(slide, left, top, width, height, lines):
    box = slide.shapes.add_textbox(Cm(left), Cm(top), Cm(width), Cm(height))
    _text(box.text_frame, lines)
    return box


def test_lines_of_text_boxes_laid_over_each_other_are_read_top_to_bottom():
    # Retail's template p4: both Chinese lines in one tall box, each English line in a box of its
    # own laid over the gap under its Chinese line.
    def build(slide):
        text_box(slide, 1, 9, 19, 8, [line("满1,800元赠送运动水杯", 36), line("", 36), line("", 36), line("满2,800元赠送大容量充电宝", 36)])
        text_box(slide, 1, 10.7, 19, 1, [line("Spend 1,800 get a water bottle", 14)])
        text_box(slide, 1, 15.3, 19, 1, [line("Spend 2,800 get a power bank", 14)])

    sample = read(page_with(build))

    assert [item.pair for item in sample.items] == [
        ("满1,800元赠送运动水杯", "Spend 1,800 get a water bottle"), ("满2,800元赠送大容量充电宝", "Spend 2,800 get a power bank"),
    ]


@pytest.mark.parametrize("font_scale, size", [(None, 18.0), ("50000", 9.0)])
def test_a_line_without_a_size_of_its_own_shows_the_decks_default(font_scale, size):
    def build(slide):
        box = text_box(slide, 1, 9, 19, 6, [line("单笔消费满3件，享额外9折", 32)])
        box.text_frame.add_paragraph().add_run().text = "Extra 10% off on 3 or more items"  # no size set
        if font_scale:  # PowerPoint's "shrink text on overflow"
            body = box.text_frame._txBody.find(qn("a:bodyPr"))
            body.append(body.makeelement(qn("a:normAutofit"), {"fontScale": font_scale}))

    sample = read(page_with(build))

    assert sample.items[0].pair[1] == "Extra 10% off on 3 or more items"
    assert sample.items[0].en.size_pt == size


def test_a_big_figure_in_a_box_of_its_own_goes_into_the_gap_in_its_line():
    # Retail's template p9: 全场 2 折起, the 2 bigger, in its own box over the gap.
    def build(slide):
        text_box(slide, 1, 9, 19, 2.5, [line("全场    折起", 53)])
        text_box(slide, 8.4, 8.8, 4.2, 2.6, [line("2", 63)])
        text_box(slide, 1, 11.6, 19, 1.4, [line("Up to 80% off", 22)])
        text_box(slide, 1, 13.2, 19, 4, [line("单笔消费满3件，享额外9折", 32), line("Extra 10% off", 18)])

    sample = read(page_with(build))

    assert [item.pair for item in sample.items] == [("全场2折起", "Up to 80% off"), ("单笔消费满3件，享额外9折", "Extra 10% off")]
    assert sample.describe_levels()["hero"]["cn_pt"] == 53
