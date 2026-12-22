"""Learning a template from finished POPs and re-laying them (apps/pop/learn.py, relayout.py)."""

import io

import pytest
from pptx import Presentation

from apps.pop import layout, learn, relayout
from apps.pop.tests.samples import make_template

HERO = ("全场2折起", 60, False, "112233", "Noto Sans SC Regular")
HERO_EN = ("UP TO 80% OFF", 24, False, "112233", "BrownStd")


def item(text, size, en=None, en_size=16):
    # Style-learning fixtures also need truthful bilingual facts now that the normal generator
    # checks correspondence; the previous helper supplied the same spend/save for every offer.
    en = en or {"2件折上8折":"BUY 2 GET EXTRA 20% OFF", "3件折上7折":"BUY 3 GET EXTRA 30% OFF",
                "满1,000元减100元":"SPEND 1,000 RMB SAVE 100 RMB", "满2,000元减250元":"SPEND 2,000 RMB SAVE 250 RMB",
                "7折":"30% OFF", "精选商品":"SELECTED ITEMS"}[text]
    return [(text, size, False, "112233", "Noto Sans SC Regular"), (en, en_size, False, "112233", "BrownStd")]


# Three finished POPs of one design: different logos and offers, the body at 40 pt.
FINISHED = [
    {"logo": (6.0, 4.0, 9.0, 4.0), "lines": [HERO, HERO_EN] + item("2件折上8折", 40)},
    {"logo": (6.5, 4.5, 8.0, 3.0), "lines": item("满1,000元减100元", 40) + item("满2,000元减250元", 40)},
    {"logo": (7.0, 4.0, 7.0, 5.0), "lines": [HERO, HERO_EN] + item("2件折上8折", 40) + item("3件折上7折", 40)},
]


def presentation(data):
    return layout.open_presentation(io.BytesIO(data))


def test_pages_are_grouped_by_their_background():
    data = make_template(names=None, pages=4, backgrounds=["white", "white", "orange", "white"])

    assert learn.design_groups(presentation(data)) == [[1, 2, 4], [3]]


def test_the_layout_is_the_middle_of_the_finished_pages():
    prs = presentation(make_template(names=None, pages=3, variants=FINISHED))
    read = learn.readings(prs, [1, 2, 3])

    learned = learn.learn(prs, [1, 2, 3])

    areas = sorted(r.logo.area_cm2 for r in read)
    assert learned["pages"] == [1, 2, 3]
    assert learned["logo"]["area_cm2"] == pytest.approx(areas[1], abs=0.01)  # the median logo
    assert learned["logo"]["max"][1] >= max(r.logo.visible.height for r in read)
    # Hero: pages 1 and 3 have a 60 pt first line over a 40 pt body, page 2 doesn't: 2 of 3 say 1.5.
    assert learned["levels"]["hero"]["ratio"] == pytest.approx(1.5)
    assert learned["body_pt"] == 40.0  # the largest body size of the finished pages


def test_one_big_first_line_is_not_the_design():
    variants = [FINISHED[1], FINISHED[1], FINISHED[0]]  # only one page of three has a hero
    learned = learn.learn(presentation(make_template(names=None, pages=3, variants=variants)), [1, 2, 3])

    assert learned["levels"]["hero"] is None


def test_fewer_than_three_finished_pages_teach_nothing():
    prs = presentation(make_template(names=None, pages=3, variants=FINISHED))

    assert learn.learn(prs, [1, 2]) is None
    assert learn.learn(prs, [1, 2, 3], excluded=[3]) is None


def test_the_learned_layout_replaces_the_sample_pages():
    prs = presentation(make_template(names=None, pages=3, variants=FINISHED))
    learned = learn.learn(prs, [1, 2, 3])

    sample = learn.apply(layout.inspect(prs, 2), learned)

    assert sample.logo.area_cm2 == learned["logo"]["area_cm2"]
    assert sample.centre_y == learned["centre_y_cm"]
    assert sample.spec.level("hero").ratio == pytest.approx(1.5)  # though page 2 itself has no hero
    assert sample.spec.cn_max_pt == 40


def test_re_laying_the_finished_pages_shows_how_close_they_come(tmp_path):
    data = make_template(names=None, pages=3, variants=FINISHED)
    learned = learn.learn(presentation(data), [1, 2, 3])
    out = tmp_path / "comparison.pptx"

    rows = relayout.compare(io.BytesIO(data), [1, 2, 3], 1, learned, out)

    assert [row["page"] for row in rows] == [1, 2, 3]
    assert rows[0]["size"] == rows[2]["size"] == 0  # the hero and body sizes come back
    # Page 2's two spend-and-save offers are parallel: they keep one size, as on the page.
    assert rows[1]["size"] == 0
    deck = Presentation(out)
    labels = [next(shape.text_frame.text for shape in slide.shapes if shape.name == "对照说明") for slide in deck.slides]
    assert labels == ["原稿 · 第 1 页", "系统重排 · 第 1 页", "原稿 · 第 2 页", "系统重排 · 第 2 页", "原稿 · 第 3 页", "系统重排 · 第 3 页"]


def test_big_differences_are_flagged():
    reading = layout.read(io.BytesIO(make_template(names=None)))

    class Result:
        logo_missing, logo_width_cm, logo_height_cm, sizes = False, 1.0, 1.0, [("body", 30, 12), ("body", 16, 8)]
        top_cm = reading.logo.visible.top + 2.0

    row = relayout.deviation(1, reading, Result)

    assert row["flag"] and row["position_cm"] == pytest.approx(2.0) and row["size"] == pytest.approx(0.25)


def test_a_vector_logo_is_re_laid_as_it_is(tmp_path, monkeypatch):
    # Vector art (EMF, SVG) Pillow can't draw: the re-layout takes the original picture in the
    # frame the template gives it, and its size is compared by its frame.
    monkeypatch.setattr(layout, "_picture_image", lambda slide, picture: None)
    data = make_template(names=None, pages=3, variants=FINISHED)
    out = tmp_path / "comparison.pptx"

    [row] = relayout.compare(io.BytesIO(data), [2], 2, None, out)

    original, laid = Presentation(out).slides
    logo = next(shape for shape in laid.shapes if shape.name.startswith("Logo "))
    source = next(shape for shape in original.shapes if shape.shape_type == 13 and shape.name == "图片 1")
    assert logo.image.blob == source.image.blob
    assert logo.width / logo.height == pytest.approx(source.width / source.height, rel=0.01)
    assert row["logo_area"] == pytest.approx(0, abs=0.01) and row["notes"] == ["原稿的 Logo 是矢量图，按外框比较大小"]


def test_the_body_starts_from_the_largest_finished_size():
    # A short offer set big on one page, a long one smaller on another: start from the big one and
    # let the fitting shrink the long one, as Retail's designers do.
    variants = [
        {"logo": FINISHED[0]["logo"], "lines": item("7折", 60) + item("精选商品", 40)},
        {"logo": FINISHED[1]["logo"], "lines": item("满1,000元减100元", 40) + item("满2,000元减250元", 40)},
        FINISHED[2],
    ]
    learned = learn.learn(presentation(make_template(names=None, pages=3, variants=variants)), [1, 2, 3])

    assert learned["body_pt"] == 60.0


def test_templates_learned_with_sizes_per_item_count_still_work():
    prs = presentation(make_template(names=None, pages=3, variants=FINISHED))
    learned = learn.learn(prs, [1, 2, 3])
    del learned["body_pt"]
    learned["body_by_count"] = [[2, 44.0], [3, 40.0]]  # as stored before 2026-11-06

    assert learn.apply(layout.inspect(prs, 2), learned).spec.cn_max_pt == 44



def test_a_learned_template_keeps_retails_sizes_and_widths():
    prs = presentation(make_template(names=None, pages=3, variants=FINISHED))
    learned = learn.learn(prs, [1, 2, 3])

    spec = learn.apply(layout.inspect(prs, 2), learned).spec

    assert spec.body_line_cm == 0  # finished pages show Retail's sizes for short offers: no growth
    assert spec.line_cm == learned["line_cm"] > 0
