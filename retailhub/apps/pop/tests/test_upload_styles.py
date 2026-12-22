"""New-upload regressions: inherited styles must survive the mixed-language output box."""
import io
from dataclasses import replace

import pytest
from pptx import Presentation
from pptx.oxml.ns import qn

from apps.pop import composition, layout, textfit as tf
from apps.pop.generator import Page, build_deck, template_sample
from apps.pop.tests.samples import make_template


def styled_template():
    prs = Presentation(io.BytesIO(make_template(grouped=True)))
    group = next(s for s in prs.slides[0].shapes if s.name == "文案")
    cn, en = [s for s in group.shapes if s.has_text_frame]
    cn.text_frame.paragraphs[0].runs[0]._r.rPr.set("spc", "193")
    paragraph = en.text_frame.paragraphs[0]._p
    paragraph.pPr.attrib.pop("algn", None)
    lst = en._element.find(f"{qn('p:txBody')}/{qn('a:lstStyle')}")
    lvl = lst.makeelement(qn("a:lvl1pPr"), {"algn": "ctr"})
    rpr = lvl.makeelement(qn("a:defRPr"), {"spc": "75", "b": "1"})
    lvl.append(rpr)
    lst.append(lvl)
    return prs


def test_local_list_alignment_and_run_defaults_survive_generation(tmp_path):
    source, out = tmp_path / "template.pptx", tmp_path / "out.pptx"
    styled_template().save(source)
    build_deck(source, [Page("A", "消费满4,500元赠送棒球帽", "SPEND 4,500 RMB AND RECEIVE A FREE BASEBALL CAP")], out)
    copy = next(s for s in Presentation(out).slides[0].shapes if s.name == "POP 文案")
    english = [p for p in copy.text_frame.paragraphs if p.text.startswith("SPEND")]
    assert english and english[0]._p.pPr.get("algn") == "ctr"
    assert english[0].runs[0]._r.rPr.get("spc") == "75"


def test_template_tracking_is_in_measurement_and_survives_role_targets():
    sample = template_sample(styled_template())
    assert sample.spec.cn_tracking_pt == pytest.approx(1.93)
    assert sample.spec.en_tracking_pt == pytest.approx(.75)
    pairs = [("消费满4,500元赠送棒球帽", "SPEND 4,500 RMB AND RECEIVE A FREE BASEBALL CAP")]
    laid = composition.arrange(pairs, 15.5, 20, sample.spec, 3, 3.23)
    for block in laid.fit.blocks:
        level = laid.spec.level(block.role)
        for text in block.cn_lines:
            assert tf.width_cm(text, "cn", block.cn_pt, level.cn_bold, level.cn_tracking_pt) <= 15.5 * tf.WIDTH_SLACK
    assert not laid.fit.overflow


def test_tracking_width_counts_character_gaps_in_points():
    text = "消费满4,500元赠送棒球帽"
    normal = tf.width_cm(text, "cn", 40)
    assert tf.width_cm(text, "cn", 40, tracking_pt=1.93) - normal == pytest.approx((len(text)-1)*1.93*tf.CM_PER_PT)
    lines = tf.balanced(text, "cn", 40, normal + .01, tracking_pt=1.93)
    assert len(lines) > 1
    assert "".join(lines) == text


def test_sparse_template_gap_is_not_a_dense_pages_floor():
    spec = tf.Spec(48, 20/48, single_max_pt=48)
    one = composition.arrange([("精选商品3折起", "SELECTED ITEMS UP TO 70% OFF")], 15.5, 22, spec, 3, 3.23)
    many = composition.arrange([(f"{n}件折上8折", f"BUY {n} GET EXTRA 20% OFF") for n in range(2, 5)], 15.5, 22, spec, 3, 3.23)
    assert one.gap_cm == pytest.approx(3.23)
    assert many.gap_cm < 2.1
    assert not many.fit.overflow


def test_sample_logo_is_not_narrower_than_its_own_width_cap():
    sample = layout.read(io.BytesIO(make_template(names=None, logo=(4,4,13,2), logo_picture=True)))
    assert sample.logo.max_width >= min(sample.copy_width, sample.logo.visible.width)


def test_paragraph_defaults_override_local_list_and_run_overrides_both():
    prs = styled_template()
    group = next(s for s in prs.slides[0].shapes if s.name == "文案")
    en = list(group.shapes)[1]
    p = en.text_frame.paragraphs[0]._p
    run = p.find(qn("a:r"))
    run.rPr.attrib.pop("sz", None)
    p.pPr.append(p.makeelement(qn("a:defRPr"), {"sz": "2200", "spc": "125"}))
    sample = template_sample(prs)
    assert sample.en.size_pt == 22
    assert sample.en.tracking_pt == 1.25
    run.rPr.set("sz", "2300")
    run.rPr.set("spc", "25")
    sample = template_sample(prs)
    assert sample.en.size_pt == 23
    assert sample.en.tracking_pt == .25


def test_master_alignment_is_materialized_without_modifying_uploaded_xml():
    prs = styled_template()
    slide = prs.slides[0]
    group = next(s for s in slide.shapes if s.name == "文案")
    en = list(group.shapes)[1]
    body = en._element.find(qn("p:txBody"))
    for child in list(body.find(qn("a:lstStyle"))):
        body.find(qn("a:lstStyle")).remove(child)
    master = slide.slide_layout.slide_master._element
    other = master.find(f"{qn('p:txStyles')}/{qn('p:otherStyle')}/{qn('a:lvl1pPr')}")
    other.set("algn", "r")
    before = slide._element.xml
    sample = template_sample(prs)
    assert sample.en.alignment == "r"
    assert slide._element.xml == before


def test_long_tracked_gift_wraps_at_a_business_boundary_not_inside_its_verb():
    text = "消费满4,500元赠送棒球帽"
    assert tf.balanced(text, "cn", 46, 15.5 * tf.WIDTH_SLACK, tracking_pt=1.93) == ["消费满4,500元", "赠送棒球帽"]


def test_copy_keeps_final_font_descent_guard_inside_the_lower_limit():
    from apps.pop.generator import plan_page, COPY_TAIL_CLEARANCE_CM
    sample = template_sample(styled_template())
    sample = replace(sample, centre_y=sample.bottom_limit)
    plan = plan_page(sample, Page("A", "全场7折起", "ALL ITEMS UP TO 30% OFF"))
    assert plan.top + plan.height <= sample.bottom_limit - COPY_TAIL_CLEARANCE_CM + .001
    assert not plan.fit.overflow
