"""Visible, proportional page logos: the copy fit determines the room, not the offer count."""
from dataclasses import replace
from io import BytesIO

import pytest
from PIL import Image, ImageDraw
from pptx import Presentation

from apps.pop import generator, layout, logos
from apps.pop.tests.samples import VILLAGE_A4, make_template, wordmark

SHORT = ("全场7折起", "ALL ITEMS UP TO 30% OFF")
DENSE = ("，".join(f"满{n},000元减{n}88元" for n in range(1, 6)),
         ", ".join(f"SPEND {n},000 RMB AND SAVE {n}88 RMB" for n in range(1, 6)))


@pytest.fixture
def sample():
    return layout.read(VILLAGE_A4)


def page(copy=SHORT, image=None, **kwargs):
    return generator.Page("Example", *copy, BytesIO(image or wordmark()), **kwargs)


def test_same_logo_grows_on_sparse_page_and_yields_to_dense_copy(sample):
    width, height = generator.logo_size(sample, 384 / 100)
    short = generator.plan_page(sample, page())
    dense = generator.plan_page(sample, page(DENSE))
    assert dense.logo.width < width < short.logo.width <= sample.logo.max_width
    assert dense.logo.height < height < short.logo.height <= sample.logo.max_height
    for plan in (short, dense):
        assert not plan.fit.overflow
        assert plan.logo.width / plan.logo.height == pytest.approx(3.84)
        assert plan.top >= sample.top_limit
        assert plan.top + plan.height <= sample.bottom_limit - generator.COPY_TAIL_CLEARANCE_CM + .001
        assert plan.copy_top > plan.top + plan.logo.height


def test_same_copy_responds_to_printable_height_not_just_item_count(sample):
    short = generator.plan_page(sample, page())
    tight = replace(sample, top_limit=sample.centre_y - 4, bottom_limit=sample.centre_y + 4)
    packed = generator.plan_page(tight, page())
    assert packed.logo.width < short.logo.width
    assert not packed.fit.overflow
    assert packed.fit.cn_pt == short.fit.cn_pt


def test_visual_weight_and_outer_margins_are_independent(sample):
    def mark(stroke, padding, background):
        source = Image.new("RGBA", (600 + 2 * padding, 200 + 2 * padding), background)
        ImageDraw.Draw(source).rectangle((padding, padding, padding + 599, padding + 199), outline="black", width=stroke)
        stream = BytesIO()
        source.save(stream, format="PNG")
        return stream.getvalue()

    light = generator.plan_page(sample, page(image=mark(8, 10, "white")))
    for bg in ("white", (0, 0, 0, 0)):
        padded = generator.plan_page(sample, page(image=mark(8, 180, bg)))
        assert padded.logo.width == pytest.approx(light.logo.width)
    heavy = generator.plan_page(sample, page(image=mark(80, 180, "white")))
    assert heavy.logo.width < light.logo.width


def test_very_wide_wordmark_can_use_spare_width_in_a_picture_template():
    sample = layout.read(BytesIO(make_template(logo_picture=True)))
    data = wordmark((1200, 100))
    mark = generator.plan_page(sample, page(image=data)).logo
    assert sample.logo.max_width < mark.width <= sample.copy_width
    assert mark.width / mark.height == pytest.approx(1184 / 100)


def test_auto_growth_respects_existing_dpi_warning_and_centre(sample, settings):
    settings.POP_LOGO_MIN_DPI = 120
    width, _ = generator.logo_size(sample, 3.84)
    low = generator.plan_page(sample, page())
    assert low.logo.width <= width and low.logo.dpi < 120
    settings.POP_LOGO_MIN_DPI = 50
    offset = generator.plan_page(replace(sample, centre_y=sample.top_limit + 1), page())
    assert offset.logo.width <= width
    assert offset.top == sample.top_limit


def test_brand_then_page_percentage_and_reset_use_the_automatic_base(sample):
    data = wordmark((800, 200))
    auto = generator.plan_page(sample, page(image=data, logo_scale=1.1))
    manual = generator.plan_page(sample, page(image=data, logo_scale=1.1, logo_percent=115))
    assert manual.logo.width == pytest.approx(auto.logo.width * 1.15)
    assert manual.logo.height == pytest.approx(auto.logo.height * 1.15)
    assert generator.plan_page(sample, page(image=data, logo_scale=1.1, logo_percent=100)).logo == auto.logo
    assert generator.plan_page(sample, page(image=data, logo_scale=1.1, logo_percent=200)).logo.width <= sample.copy_width


def test_final_size_matches_manifest_and_picture_on_retry(tmp_path, sample):
    path = tmp_path / "auto.pptx"
    first = generator.plan_page(sample, page())
    assert first.candidate_count > 1
    [result] = generator.build_deck(VILLAGE_A4, [page(layout_rank=1)], path)
    mark, = [s for s in Presentation(path).slides[0].shapes if s.name.startswith("Logo ")]
    assert result.plan["rank"] == 1
    assert mark.width.cm == pytest.approx(first.logo.width, abs=.001)
    assert mark.width.cm == pytest.approx(result.plan["logo"]["width_cm"], abs=.001)
    assert mark.height.cm == pytest.approx(result.plan["logo"]["height_cm"], abs=.001)
    assert mark.left.cm + mark.width.cm / 2 == pytest.approx(sample.column_x, abs=.001)
    assert result.logo_dpi == round(logos.print_dpi(384, mark.width.cm))


def test_one_wrapped_offer_is_not_treated_as_a_short_headline(sample):
    gift = ("单笔实付满3,300元赠限量版丝巾或羊毛帽子1件（数量有限，送完即止）",
            "SPEND 3,300 RMB AND GET A FREE LIMITED EDITION SILK SCARF OR WOOL HAT")
    wrapped = generator.plan_page(sample, page(gift))
    short = generator.plan_page(sample, page())
    assert wrapped.fit.height_cm > short.fit.height_cm
    assert wrapped.logo.width < short.logo.width
    assert not wrapped.fit.overflow


def test_portrait_mark_keeps_its_ratio_and_the_template_height_limit(sample):
    data = wordmark((140, 350))
    mask = logos.logo_mask(BytesIO(data))
    short = generator.plan_page(sample, page(image=data))
    dense = generator.plan_page(sample, page(DENSE, data))
    assert dense.logo.height < short.logo.height <= sample.logo.max_height
    for plan in (short, dense):
        assert plan.logo.width / plan.logo.height == pytest.approx(mask.width / mask.height)
        assert not plan.fit.overflow


def test_transparent_image_uses_the_same_fallback_as_missing_logo(sample):
    image = BytesIO()
    Image.new("RGBA", (100, 100)).save(image, format="PNG")
    blank = generator.plan_page(sample, page(image=image.getvalue(), logo_percent=175))
    missing = generator.plan_page(sample, generator.Page("Example", *SHORT))
    assert blank.logo == missing.logo and blank.logo.png is None


def test_extra_room_cannot_trade_one_blocks_readability_for_another(sample):
    from apps.pop import composition, structure
    document = structure.parse(*DENSE)
    base = composition.arrange(document.pairs, sample.copy_width, 20, sample.spec, 2, sample.gap_cm, document=document)
    blocks = list(base.fit.blocks)
    blocks[0] = replace(blocks[0], cn_pt=blocks[0].cn_pt + 4)
    blocks[1] = replace(blocks[1], en_pt=blocks[1].en_pt - 1)
    proposed = replace(base, fit=replace(base.fit, blocks=blocks), score=(0,))
    assert not generator._copy_not_worse(base, proposed)


def test_taller_native_wrapped_headline_is_not_enlarged_to_fill_the_gap(sample):
    from apps.pop import composition, structure
    document = structure.parse(*SHORT)
    base = composition.arrange(document.pairs, 16, 20, sample.spec, 2, sample.gap_cm, document=document)
    heading = replace(base.fit.blocks[0], role=generator.HERO, cn_lines=["精选商品", "5折起"], cn_pt=105)
    base = replace(base, fit=replace(base.fit, blocks=[heading]))
    proposed = replace(base, fit=replace(base.fit, blocks=[replace(heading, cn_pt=108)]), score=(0,))
    assert not generator._copy_not_worse(base, proposed)
