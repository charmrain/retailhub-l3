import io

import pytest
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.ns import qn
from pptx.util import Emu

from apps.pop import layout
from apps.pop.errors import PopError
from apps.pop.generator import Page, build_deck, logo_size
from apps.pop.tests.samples import VILLAGE_A4, make_template, png, wordmark

JOSEPH_CN = "精选商品3折起，满3,000元减288元"
JOSEPH_EN = "SELECTED ITEMS UP TO 70% OFF, SPEND 3,000 RMB AND SAVE 288 RMB"


@pytest.fixture
def custom(tmp_path):
    """A template with decorations on its sample page, written to disk."""
    path = tmp_path / "custom.pptx"
    path.write_bytes(make_template())
    return path


def build(template, pages, tmp_path):
    out = tmp_path / "pop.pptx"
    results = build_deck(template, pages, out)
    return Presentation(out), results


def copy_box(slide):
    [shape] = [shape for shape in slide.shapes if shape.name == "POP 文案"]
    return shape


def cm(value):
    return Emu(value).cm


def test_one_a4_slide_per_store_on_the_template_background(tmp_path):
    deck, _ = build(VILLAGE_A4, [Page("Golden Goose", "全场7折起", "ALL ITEMS UP TO 30% OFF"), Page("Joseph", JOSEPH_CN, JOSEPH_EN)], tmp_path)

    assert len(deck.slides) == 2  # the template's sample slide is gone
    assert (round(cm(deck.slide_width), 1), round(cm(deck.slide_height), 1)) == (21.0, 29.7)
    for slide in deck.slides:
        background = slide.shapes[0]
        assert background.shape_type == MSO_SHAPE_TYPE.PICTURE
        # Exactly where Retail put it on the sample page (0.02 cm short of the page edge).
        assert cm(background.width) == pytest.approx(21.0, abs=0.05)
        assert cm(background.height) == pytest.approx(29.7, abs=0.05)
        assert len(background.image.blob) > 1_000_000  # the template's background photo, carried over
        assert not [shape for shape in slide.shapes if layout.is_marker(shape._element)]  # no LOGO / 文案 marker printed


def test_decorations_on_the_sample_page_appear_on_every_slide(custom, tmp_path):
    deck, _ = build(custom, [Page("A", "全场7折起", "ALL ITEMS UP TO 30% OFF"), Page("B", "全场8折", "20% OFF")], tmp_path)

    for slide in deck.slides:
        names = [shape.name for shape in slide.shapes]
        assert {"装饰", "条款"} <= set(names)
        [picture] = [shape for shape in slide.shapes if shape.name == "装饰"]
        assert Image.open(io.BytesIO(picture.image.blob)).getpixel((5, 5))[:3] == (255, 0, 0)


def test_copy_is_chinese_above_english_item_by_item(tmp_path):
    deck, _ = build(VILLAGE_A4, [Page("Joseph", JOSEPH_CN, JOSEPH_EN)], tmp_path)

    slide = deck.slides[0]
    assert "JOSEPH" in [shape.text_frame.text for shape in slide.shapes if shape.has_text_frame]  # stands in for the logo
    paragraphs = [paragraph.text for paragraph in copy_box(slide).text_frame.paragraphs]
    assert paragraphs == ["精选商品3折起", "SELECTED ITEMS UP TO 70% OFF", "满3,000元减288元", "SPEND 3,000 RMB AND SAVE 288 RMB"]


def test_fonts_colour_and_sizes_follow_the_sample(tmp_path):
    copy = Page("Golden Goose", "全场7折起，满1,000元减100元", "ALL ITEMS UP TO 30% OFF, SPEND 1,000 RMB SAVE 100 RMB")
    deck, [result] = build(VILLAGE_A4, [copy], tmp_path)

    cn, en = copy_box(deck.slides[0]).text_frame.paragraphs[:2]
    cn_run, en_run = cn.runs[0], en.runs[0]
    assert (cn_run.font.name, cn_run.font.size.pt, str(cn_run.font.color.rgb)) == ("Noto Sans SC Regular", 44, "34501E")
    assert cn_run._r.rPr.find(qn("a:ea")).get("typeface") == "Noto Sans SC Regular"
    assert (en_run.font.name, en_run.font.size.pt, str(en_run.font.color.rgb)) == ("BrownStd", 20, "34501E")
    assert (result.cn_pt, result.en_pt) == (44, 20)


def test_a_bold_black_sample_gives_bold_black_copy(tmp_path):
    template = tmp_path / "bold.pptx"
    template.write_bytes(make_template(lines=[("满1,000元减100元", 54, True, "000000", "BrownStd"), ("SPEND 1,000 RMB", 20, True, "000000", "BrownStd")]))

    deck, [result] = build(template, [Page("A", "全场7折起", "ALL ITEMS UP TO 30% OFF")], tmp_path)

    cn_run = copy_box(deck.slides[0]).text_frame.paragraphs[0].runs[0]
    assert (cn_run.font.bold, str(cn_run.font.color.rgb), cn_run.font.size.pt) == (True, "000000", 54)


def logos_on(slide):
    return [shape for shape in slide.shapes if shape.name.startswith("Logo ")]


def test_sample_area_sets_the_reference_and_sparse_pages_use_available_room(tmp_path):
    wide, square = tmp_path / "wide.png", tmp_path / "square.png"
    wide.write_bytes(wordmark((400, 100)))
    square.write_bytes(wordmark((200, 200)))

    deck, results = build(VILLAGE_A4, [Page("A", "全场7折起", "30% OFF", wide), Page("B", "全场7折起", "30% OFF", square)], tmp_path)

    sizes = []
    for slide in deck.slides:
        [picture] = logos_on(slide)
        sizes.append((cm(picture.width), cm(picture.height)))
        assert abs(cm(picture.left + picture.width // 2) - 10.5) < 0.01  # on the column's centre line
    (wide_w, wide_h), (square_w, square_h) = sizes
    # The bundled template's LOGO rectangle is 9 x 4 cm: logos get half its area, 18 cm², at most 9 x 4.
    baseline_w, baseline_h = logo_size(layout.read(VILLAGE_A4), 384 / 100)
    assert baseline_w * baseline_h == pytest.approx(18.0, rel=0.02)
    assert baseline_w < wide_w <= 9.0 and wide_h > baseline_h
    assert wide_w / wide_h == pytest.approx(384 / 100, abs=.001)
    # The near-square logo (its strokes are 184 x 200 px) would be over 4 cm tall: capped by the height.
    assert (square_w, square_h) == (pytest.approx(4.0 * 184 / 200, abs=0.02), pytest.approx(4.0, abs=0.02))
    assert [result.logo_width_cm for result in results] == [pytest.approx(wide_w, abs=0.01), pytest.approx(square_w, abs=0.01)]


def test_logo_and_copy_are_centred_on_the_samples_line(tmp_path):
    sample = layout.read(VILLAGE_A4)
    logo = tmp_path / "logo.png"
    logo.write_bytes(wordmark((400, 100)))

    deck, _ = build(VILLAGE_A4, [Page("A", "全场7折起", "ALL ITEMS UP TO 30% OFF", logo), Page("B", JOSEPH_CN, JOSEPH_EN, logo)], tmp_path)

    centres, gaps = [], []
    for slide in deck.slides:
        [picture] = logos_on(slide)
        box = copy_box(slide)
        gaps.append(cm(box.top) - cm(picture.top + picture.height))
        assert gaps[-1] >= sample.gap_cm - 0.01
        copy_height = sum(
            line_height for line_height in (
                paragraph.runs[0].font.size.pt * 1.15 * 2.54 / 72 + (paragraph.space_before.pt if paragraph.space_before else 0) * 2.54 / 72
                for paragraph in box.text_frame.paragraphs
            )
        )
        centres.append((cm(picture.top) + cm(box.top) + copy_height) / 2)
    assert gaps[0] > gaps[1]  # the single offer deliberately gets more breathing room
    # Short or long copy, the block sits on the same centre line: longer copy reaches up and down.
    assert centres == [pytest.approx(sample.centre_y, abs=0.05), pytest.approx(sample.centre_y, abs=0.05)]


def test_logos_take_the_templates_colour(tmp_path):
    template = tmp_path / "white.pptx"
    template.write_bytes(make_template(names=None, logo_effect="white"))
    logo = tmp_path / "logo.png"
    logo.write_bytes(wordmark((400, 100), color=(200, 30, 30, 255)))

    deck, _ = build(template, [Page("A", "全场7折起", "30% OFF", logo), Page("Brand B", "全场8折", "20% OFF")], tmp_path)

    [picture] = logos_on(deck.slides[0])
    drawn = Image.open(io.BytesIO(picture.image.blob)).convert("RGBA")
    assert drawn.getpixel((drawn.width // 40, drawn.height // 2))[:3] == (255, 255, 255)
    [stand_in] = [shape for shape in deck.slides[1].shapes if shape.name.startswith("品牌名 ")]
    assert str(stand_in.text_frame.paragraphs[0].runs[0].font.color.rgb) == "FFFFFF"


def test_logo_and_copy_go_back_into_the_samples_layer_order(tmp_path):
    template = tmp_path / "found.pptx"
    template.write_bytes(make_template(names=None, title=(3.0, 0.5, 15.0, 2.5)))
    logo = tmp_path / "logo.png"
    logo.write_bytes(wordmark())

    deck, _ = build(template, [Page("A", "全场7折起", "30% OFF", logo)], tmp_path)

    names = [shape.name for shape in deck.slides[0].shapes]
    # Sample order: decoration, terms, title, logo, copy. The sample logo and copy are replaced in place.
    assert names == ["装饰", "条款", "活动标题", "Logo A", "POP 文案"]


def test_brand_display_size_and_resolution_are_applied_and_reported(tmp_path):
    small = tmp_path / "small.png"
    small.write_bytes(wordmark((40, 10), margin=2))

    _, (normal, bigger) = build(VILLAGE_A4, [Page("A", "全场7折起", "30% OFF", small), Page("B", "全场7折起", "30% OFF", small, 1.2)], tmp_path)

    assert bigger.logo_width_cm == pytest.approx(normal.logo_width_cm * 1.2, abs=0.02)
    assert normal.logo_dpi < 20 and normal.logo_low_res  # a 40 px logo printed several cm wide


def test_a_broken_logo_file_falls_back_to_the_brand_name(tmp_path):
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not a picture")

    deck, [result] = build(VILLAGE_A4, [Page("Joseph", "全场7折起", "30% OFF", broken)], tmp_path)

    assert result.logo_missing
    assert "JOSEPH" in [shape.text_frame.text for shape in deck.slides[0].shapes if shape.has_text_frame]


def test_results_report_overflow_and_whole_copy(tmp_path):
    _, results = build(
        VILLAGE_A4,
        [Page("A", "满" + "1" * 200 + "元", "X" * 300), Page("B", "全场7折起，会员再享9.5折", "ALL ITEMS UP TO 30% OFF")],
        tmp_path,
    )
    assert (results[0].overflow, results[1].overflow) == (True, False)
    assert (results[0].logo_missing, results[1].itemized) == (True, False)


def test_a_grouped_sample_works_like_a_single_box(tmp_path):
    template = tmp_path / "grouped.pptx"
    template.write_bytes(make_template(grouped=True, copy=(2.0, 10.0, 17.0, 0)))

    deck, [result] = build(template, [Page("A", JOSEPH_CN, JOSEPH_EN)], tmp_path)

    box = copy_box(deck.slides[0])
    assert (round(cm(box.left), 2), round(cm(box.width), 2)) == (2.0, 17.0)
    assert [p.text for p in box.text_frame.paragraphs][0] == "精选商品3折起"
    assert result.cn_pt <= 40


def test_add_in_tags_are_left_out_so_powerpoint_can_open_the_deck(tmp_path):
    # Slides sharing one tags part make PowerPoint refuse the file (found on Retail's own template).
    template = tmp_path / "tagged.pptx"
    template.write_bytes(make_template(tags=True))

    deck, _ = build(template, [Page("A", "全场7折起", "30% OFF"), Page("B", "全场8折", "20% OFF")], tmp_path)

    for slide in deck.slides:
        assert slide._element.find(".//" + qn("p:custDataLst")) is None
        assert not [rel for rel in slide.part.rels.values() if rel.reltype.endswith("/tags")]


def test_content_pops_cannot_carry_is_named(tmp_path):
    template = tmp_path / "chart.pptx"
    template.write_bytes(make_template(chart=True))

    with pytest.raises(PopError, match="「图表 1」含有 POP 不支持的内容.*转成图片"):
        build(template, [Page("A", "全场7折起", "30% OFF")], tmp_path)


def test_parallel_offers_keep_one_size_and_a_verified_scope_is_laid_out(tmp_path):
    # Retail (2026-11-09): 精选商品2件折上9折 / 3件折上8.5折 set its first tier bigger than the second.
    # Parallel tiers keep one size; the scope should go on a line of its own (copy rule R2).
    as_written = Page("FJALLRAVEN", "精选商品2件折上9折，3件折上8.5折", "SELECTED ITEMS BUY 2 GET EXTRA 10% OFF, BUY 3 GET EXTRA 15% OFF")
    as_ruled = Page("FJALLRAVEN", "精选商品，2件折上9折，3件折上8.5折", "SELECTED ITEMS, BUY 2 GET EXTRA 10% OFF, BUY 3 GET EXTRA 15% OFF")

    _, (written, ruled) = build(VILLAGE_A4, [as_written, as_ruled], tmp_path)

    assert [role for role, _, _ in written.sizes] == ["heading", "body", "body"]
    assert written.sizes[1][1] == written.sizes[2][1]
    assert written.notes == []
    assert written.sizes == ruled.sizes
    assert as_written.text_cn == "精选商品2件折上9折，3件折上8.5折"
    assert [role for role, _, _ in ruled.sizes] == ["heading", "body", "body"] and ruled.notes == []


def test_a_first_discount_does_not_force_an_oversized_headline(tmp_path):
    _, [result] = build(VILLAGE_A4, [Page("B", "精选商品3折起，2件折上9折", "SELECTED ITEMS UP TO 70% OFF, BUY 2 GET EXTRA 10% OFF")], tmp_path)

    assert [role for role, _, _ in result.sizes] == ["body", "body"] and result.notes == []
    assert result.sizes[0][1] == result.sizes[1][1]


def test_too_much_copy_is_marked(tmp_path):
    cn = "，".join(f"实付满{n},000元送限量版旅行收纳套装一件" for n in range(1, 8))
    en = ", ".join(f"SPEND {n},000 RMB AND GET A LIMITED EDITION TRAVEL ORGANISER SET" for n in range(1, 8))

    _, [result] = build(VILLAGE_A4, [Page("B", cn, en)], tmp_path)

    assert result.overflow or "small" in result.notes  # only fits at the smallest size, if at all


def test_page_checks_measure_lines():
    from apps.pop.generator import page_checks
    from apps.pop.textfit import Block, Fit, Spec

    spec = Spec(cn_max_pt=44, en_ratio=0.45)
    long_item = Block(cn_lines=["精选商品满3,000元", "减300元再送", "限量版礼品"], en_lines=[], cn_pt=30)
    orphan = Block(cn_lines=["实付满3,300元赠丝巾或帽", "子"], en_lines=[], cn_pt=30)

    assert page_checks([("x", "y")], Fit(30, 14, [long_item], 5.0, False), spec) == ["long"]
    assert page_checks([("x", "y")], Fit(24, 12, [orphan], 5.0, False), spec) == ["small", "orphan"]



def test_an_item_with_two_offers_and_an_empty_page_are_marked():
    from apps.pop.generator import page_checks
    from apps.pop.textfit import Block, Fit, Spec

    spec = Spec(cn_max_pt=44, en_ratio=0.45)
    two = Block(cn_lines=["满10,000元减2,000元再送限量礼盒"], en_lines=[], cn_pt=30, cn_text="满10,000元减2,000元再送限量礼盒")

    assert page_checks([("x", "y")], Fit(30, 14, [two], 3.0, False), spec, fill=0.6) == ["two"]
    pair = [Block(cn_lines=["2件9折"], en_lines=[], cn_pt=40, cn_text="2件9折"), Block(cn_lines=["3件8折"], en_lines=[], cn_pt=40, cn_text="3件8折")]
    assert page_checks([("x", "y")], Fit(40, 18, pair, 2.0, False), spec, fill=0.3) == ["sparse"]
    single = [Block(cn_lines=["全场7折"], en_lines=[], role="hero", cn_pt=66, cn_text="全场7折")]
    assert page_checks([("x", "y")], Fit(66, 30, single, 2.0, False), spec, fill=0.3) == []  # as big as it may go


@pytest.mark.django_db
def test_theme_copy_uses_the_sample_mapping_in_sketch_and_export(custom, tmp_path, media):
    from apps.pop import library, sketch
    from pptx.enum.dml import MSO_THEME_COLOR

    source = Presentation(custom)
    slide = source.slides[0]
    shape = next(s for s in slide.shapes if s.name == "文案")
    for para in shape.text_frame.paragraphs:
        para.runs[0].font.color.theme_color = MSO_THEME_COLOR.TEXT_1
    override = slide._element.find(qn("p:clrMapOvr"))
    override.clear()
    mapping = dict(slide.slide_layout.slide_master._element.find(qn("p:clrMap")).attrib, tx1="lt1")
    override.append(override.makeelement(qn("a:overrideClrMapping"), mapping))
    source.save(custom)
    sample = layout.read(custom)
    assert [sketch._colour(s.color) for s in (sample.cn, sample.en)] == ["#FFFFFF", "#FFFFFF"]
    template = library.add(custom.read_bytes(), "Winter", activate=True)
    template.preview_dir.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (620, 877), "#164577").save(template.preview_dir / "blank.jpg")
    page = Page("Adidas", JOSEPH_CN, JOSEPH_EN)
    with Image.open(io.BytesIO(sketch.draw_page(template, page))) as jpeg:
        # No white artwork: the background is blue and the text logo is black.
        assert sum(jpeg.convert("L").histogram()[221:]) > 200
    deck, _ = build(custom, [page], tmp_path)
    output = deck.slides[0]
    assert output._element.find(f"{qn('p:clrMapOvr')}/{qn('a:overrideClrMapping')}").get("tx1") == "lt1"
    for paragraph in copy_box(output).text_frame.paragraphs:
        assert paragraph.runs[0].font.color.theme_color == MSO_THEME_COLOR.TEXT_1


def test_theme_background_white_and_custom_accent_are_not_logo_colours(custom):
    from pptx.enum.dml import MSO_THEME_COLOR
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT

    source = Presentation(custom)
    slide = source.slides[0]
    shape = next(s for s in slide.shapes if s.name == "文案")
    cn, en = shape.text_frame.paragraphs
    cn.runs[0].font.color.theme_color = MSO_THEME_COLOR.BACKGROUND_1
    en.runs[0].font.color.theme_color = MSO_THEME_COLOR.ACCENT_1
    theme = slide.slide_layout.slide_master.part.part_related_by(RT.THEME)
    theme.blob = theme.blob.replace(b'4F81BD', b'134785')
    source.save(custom)
    sample = layout.read(custom)
    assert (sample.cn.color, sample.en.color, sample.logo.color) == ("FFFFFF", "134785", "000000")


def test_theme_luminance_and_explicit_black_are_respected(custom):
    from pptx.enum.dml import MSO_THEME_COLOR
    from pptx.dml.color import RGBColor

    source = Presentation(custom)
    shape = next(s for s in source.slides[0].shapes if s.name == "文案")
    cn, en = shape.text_frame.paragraphs
    cn.runs[0].font.color.theme_color = MSO_THEME_COLOR.TEXT_1
    cn.runs[0].font.color.brightness = 0.8
    en.runs[0].font.color.rgb = RGBColor(0, 0, 0)
    source.save(custom)
    sample = layout.read(custom)
    assert (sample.cn.color, sample.en.color) == ("CCCCCC", "000000")
