"""Behavioral requirements from Retail's same-content POP comparisons, without a user engine switch."""
import io
from dataclasses import replace

import pytest
from pptx import Presentation
from pptx.util import Cm
from apps.pop import composition
from apps.pop.generator import Page, build_deck
from apps.pop.textfit import Spec, Level, HERO, BODY
from apps.pop.tests.samples import make_template


def sample_spec():
    return Spec(31,17.4/31,levels={HERO:Level(48/31,23.2/48)},line_cm=14.34,body_line_cm=13.0)


def compose(pairs, room=20):
    return composition.arrange(pairs,17,room,sample_spec(),3.0,1.13)


def test_ordinary_single_uses_readable_target_not_largest_size_that_fits():
    laid=compose([('精选商品3折起','SELECTED ITEMS UP TO 70% OFF')])
    block=laid.fit.blocks[0]
    assert 40 <= block.cn_pt <= 48
    assert 16 <= block.en_pt <= 20
    assert block.en_lines==['SELECTED ITEMS UP TO 70% OFF']
    assert laid.gap_cm >= 2.0
    assert not laid.fit.overflow


def test_shared_scope_is_split_only_with_a_matching_known_english_prefix():
    pairs=[('精选商品2件折上9折','SELECTED ITEMS BUY 2 GET EXTRA 10% OFF'),('3件折上8.5折','BUY 3 GET EXTRA 15% OFF')]
    laid=compose(pairs)
    assert laid.pairs==[('精选商品','SELECTED ITEMS'),('2件折上9折','BUY 2 GET EXTRA 10% OFF'),pairs[1]]
    assert laid.fit.blocks[0].role=='heading'
    assert laid.fit.blocks[1].cn_pt==laid.fit.blocks[2].cn_pt
    assert laid.fit.blocks[1].en_pt==laid.fit.blocks[2].en_pt
    assert pairs[0][0]=='精选商品2件折上9折'  # original caller data is untouched
    unknown=composition.display_pairs([(pairs[0][0],'SPECIAL PRODUCTS BUY 2 GET EXTRA 10% OFF'),pairs[1]])
    assert unknown[0][0]==pairs[0][0]


def test_two_different_offers_do_not_get_arbitrary_first_item_enlargement():
    laid=compose([('指定商品5折起','SELECTED ITEMS UP TO 50% OFF'),('正价商品2件8折','REGULAR-PRICED ITEMS BUY 2 GET 20% OFF')])
    offers=[b for b in laid.fit.blocks if b.role==BODY]
    assert len(offers)==2 and offers[0].cn_pt==offers[1].cn_pt
    assert not laid.fit.overflow


def test_gap_reacts_to_offer_density_and_tight_pages_still_fit():
    one=compose([('精选商品3折起','SELECTED ITEMS UP TO 70% OFF')])
    pairs=[(f'{n}件折上8折',f'BUY {n} GET EXTRA 20% OFF') for n in range(2,6)]
    many=compose(pairs)
    tight=compose(pairs,room=13)
    assert one.gap_cm > many.gap_cm
    assert many.density==4
    assert not tight.fit.overflow
    assert tight.gap_cm+3+tight.fit.height_cm <= 13.001
    assert len({b.cn_pt for b in tight.fit.blocks})==1
    assert len({b.en_pt for b in tight.fit.blocks})==1


def test_complete_text_survives_and_impossible_content_is_flagged():
    text='满10,000元减2,000元再送限量礼盒（数量有限，送完即止）'
    english='SPEND 10,000 RMB SAVE 2,000 RMB AND GET A LIMITED GIFT BOX'
    laid=compose([(text,english)],room=6)
    assert ''.join(laid.fit.blocks[0].cn_lines)==text
    assert ' '.join(laid.fit.blocks[0].en_lines)==english
    assert laid.fit.overflow


def test_template_sized_single_offer_and_colours_are_not_replaced_by_an_a4_constant():
    spec=Spec(54,20/54,single_max_pt=54,cn_bold=True)
    laid=composition.arrange([('全场7折起','ALL ITEMS UP TO 30% OFF')],17,20,spec,3,1.0)
    assert laid.fit.blocks[0].cn_pt==54
    assert laid.fit.blocks[0].en_pt==20
    assert laid.spec.cn_bold


@pytest.mark.parametrize("learned", [False, True])
def test_mismatched_languages_keep_the_whole_block_without_inferred_scope(learned):
    pairs=[('精选商品2件9折，3件8折','BUY 2 GET 10% OFF')]
    laid=composition.arrange(pairs,17,20,replace(sample_spec(),from_finished_pages=learned),3,1.13,itemized=False)
    assert laid.pairs==pairs
    assert laid.fit.blocks[0].role!='hero'
    assert ''.join(laid.fit.blocks[0].cn_lines)==pairs[0][0]


def test_editor_placeholders_are_not_printed_but_real_terms_remain(tmp_path):
    prs=Presentation(io.BytesIO(make_template()))
    group=prs.slides[0].shapes.add_group_shape()
    for i,text in enumerate(['中文占位符号','Terms and Conditions Terms and Conditions','Terms and Conditions apply. Valid until 30 November.']):
        box=group.shapes.add_textbox(Cm(2),Cm(24+i),Cm(15),Cm(0.5))
        box.text=text
    path=tmp_path/'template.pptx';prs.save(path)
    out=tmp_path/'out.pptx';build_deck(path,[Page('A','全场7折起','ALL ITEMS UP TO 30% OFF')],out)
    texts=[''.join(shape.itertext()) for shape in Presentation(out).slides[0]._element.iter() if shape.tag.endswith('}t')]
    assert '中文占位符号' not in texts
    assert 'Terms and Conditions Terms and Conditions' not in texts
    assert 'Terms and Conditions apply. Valid until 30 November.' in texts


def test_repeated_finished_pages_keep_their_demonstrated_hierarchy():
    spec=Spec(40,.4,levels={HERO:Level(1.5,.4)},from_finished_pages=True)
    laid=composition.arrange([('全场2折起','UP TO 80% OFF'),('2件折上8折','BUY 2 GET EXTRA 20% OFF')],17,23,spec,3,1)
    assert [b.cn_pt for b in laid.fit.blocks]==[60,40]
    assert [b.en_pt for b in laid.fit.blocks]==[24,16]
