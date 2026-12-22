"""POP-C013 functional contracts on the actual composition/generator path, not a brand patch."""
import io
from dataclasses import replace

import pytest
from pptx import Presentation

from apps.pop import composition, structure, textfit as tf, render
from apps.pop.generator import Page, build_deck, plan_page, template_sample
from apps.pop.tests.samples import make_template


def spec():
    return tf.Spec(48, 20/48, single_max_pt=48, cn_tracking_pt=1.93)


def arrange(cn, en, *, style=None):
    doc=structure.parse(cn,en)
    return composition.arrange(doc.pairs,15.5,19.65,style or spec(),2.1,3.23,itemized=doc.itemized,document=doc)


def test_ecco_single_conditional_scope_gets_real_competing_structures():
    doc=structure.parse("精选商品2件折上8折","SELECTED ITEMS BUY 2 GET EXTRA 20% OFF")
    choices=composition.candidates(doc.pairs,15.5,19.65,spec(),2.1,3.23,document=doc)
    assert 1 < len(choices) <= 6
    assert any("source" in c.candidate_id for c in choices)
    assert any("scoped" in c.candidate_id for c in choices)
    best=composition.select_candidate(choices)
    assert best.pairs==[("精选商品","SELECTED ITEMS"),("2件折上8折","BUY 2 GET EXTRA 20% OFF")]
    assert best.fit.blocks[-1].cn_pt==48
    assert best.density==1 and not best.fit.overflow
    assert composition.select_candidate(list(reversed(choices))).candidate_id==best.candidate_id


def test_short_unconditional_discount_is_not_mechanically_split():
    laid=arrange("精选商品3折起","SELECTED ITEMS UP TO 70% OFF")
    assert laid.pairs==[("精选商品3折起","SELECTED ITEMS UP TO 70% OFF")]
    assert laid.density==1


def test_local_conditions_and_distinct_scopes_keep_ownership():
    cn="全场2折起，新会员购买1,000元送手机支架，含西装购物满3,000元赠送西装套"
    en="ALL ITEMS UP TO 80% OFF, NEW MEMBERS SPEND 1,000 RMB AND RECEIVE A FREE PHONE STAND, SPEND 3,000 RMB ON PURCHASES INCLUDING SUITS AND RECEIVE A FREE SUIT SET"
    doc=structure.parse(cn,en)
    assert doc.aligned
    assert len(doc.offers)==3
    assert "新会员" in doc.offers[1].cn and "新会员" not in doc.offers[2].cn
    assert "含西装" in doc.offers[2].cn
    assert doc.offers[1].parallel_key!=doc.offers[2].parallel_key
    assert len({g.id for g in doc.groups})==len(doc.groups)
    assert all(g.cn_spans for g in doc.groups if g.cn)


def test_equal_item_counts_are_not_sufficient_for_bilingual_alignment():
    doc=structure.parse("2件折上9折，3件折上8折","BUY 3 GET EXTRA 20% OFF, BUY 2 GET EXTRA 10% OFF")
    assert not doc.aligned
    assert "bilingual" in doc.issues
    assert structure.content_key(''.join(c for c,_ in doc.pairs))==structure.content_key(doc.text_cn)
    assert structure.content_key(''.join(e for _,e in doc.pairs))==structure.content_key(doc.text_en)


def test_discount_equivalence_and_bogo_tiers_are_understood():
    doc=structure.parse("买2件得3件，买3件得5件","BUY 2 GET 3 ITEMS, BUY 3 GET 5 ITEMS")
    assert doc.aligned and len(doc.offers)==2
    assert doc.offers[0].parallel_key==doc.offers[1].parallel_key
    assert structure.parse("2件折上8.5折","BUY 2 GET EXTRA 15% OFF").aligned


def test_stale_mechanics_cannot_restore_old_quantity_or_scope():
    doc=structure.parse("正价商品3件折上8折","REGULAR-PRICED ITEMS BUY 3 GET EXTRA 20% OFF",mechanics=[{"type":"extra_percent_off","value":20,"scope":"精选商品","condition":"购买2件"}])
    assert doc.hint_rejections
    assert "2件" not in ''.join(c for c,_ in doc.pairs)
    assert doc.fingerprint==structure.parse(doc.text_cn,doc.text_en).fingerprint
    assert doc.offers[0].scope=="正价商品"


@pytest.mark.parametrize("cn,en",[("单笔消费满1,000元折上9折","SPEND 1,000 RMB IN A SINGLE TRANSACTION AND GET EXTRA 10% OFF"),("精选商品折上买2件得3件","SELECTED ITEMS ON TOP OF DISCOUNT BUY 2 GET 3 ITEMS"),("精选商品满10,000元折上7折","SELECTED ITEMS SPEND 10,000 RMB AND GET EXTRA 30% OFF")])
def test_planned_lines_do_not_split_numeric_units(cn,en):
    laid=arrange(cn,en)
    assert not laid.fit.overflow
    for block, pair in zip(laid.fit.blocks,laid.pairs):
        assert not tf.protected_breaks(pair[0],block.cn_lines)
        assert not tf.protected_breaks(pair[1],block.en_lines)


def test_actual_role_floors_hold_after_local_shrinking():
    style=tf.Spec(24, .5,cn_min_pt=24,en_min_pt=12)
    laid=arrange("满123,456,789元减12,345,678元","SPEND 123,456,789 RMB AND SAVE 12,345,678 RMB",style=style)
    assert all(b.cn_pt>=24 for b in laid.fit.blocks if b.role!=tf.NOTE)
    assert all(b.en_pt>=12 for b in laid.fit.blocks if b.en_lines)


def test_english_note_is_not_lost_on_note_role(tmp_path):
    source=tmp_path/'template.pptx';source.write_bytes(make_template())
    page=Page("A","全场7折起，（数量有限）","ALL ITEMS UP TO 30% OFF, (WHILE STOCKS LAST)",items=[("全场7折起","ALL ITEMS UP TO 30% OFF"),("（数量有限）","(WHILE STOCKS LAST)")])
    out=tmp_path/'out.pptx';build_deck(source,[page],out)
    copy=next(s for s in Presentation(out).slides[0].shapes if s.name=='POP 文案')
    assert '(WHILE STOCKS LAST)' in copy.text


def test_ordered_render_instances_catch_collapse_reversal_and_missing_duplicate():
    assert render.broken_lines(["精选商品","2件折上8折"],["精选商品2件折上8折"])
    assert render.broken_lines(["2件折上8折","3件折上7折"],["3件折上7折","2件折上8折"])
    assert render.broken_lines(["SELECTED ITEMS","SELECTED ITEMS"],["SELECTED ITEMS"])


def test_normal_generator_and_preview_share_candidate_identity(tmp_path):
    source=tmp_path/'template.pptx';source.write_bytes(make_template(lines=[("精选商品4折起",48,False,"34501E","Noto Sans SC Regular"),("SELECTED ITEMS UP TO 60% OFF",20,False,"34501E","BrownStd")]))
    sample=template_sample(Presentation(source),adjust={'copy_width_cm':15.5,'top_cm':3.1,'bottom_cm':23})
    page=Page('Ecco','精选商品2件折上8折','SELECTED ITEMS BUY 2 GET EXTRA 20% OFF')
    plan=plan_page(sample,page)
    out=tmp_path/'out.pptx';[result]=build_deck(source,[page],out,adjust={'copy_width_cm':15.5,'top_cm':3.1,'bottom_cm':23})
    assert plan.candidate_id==result.plan['candidate_id']
    assert result.plan['source_cn']==page.text_cn
    assert result.plan['source_en']==page.text_en
    assert result.plan['offer_count']==1


@pytest.mark.parametrize("cn,en",[("单件9折","BUY 1 GET 10% OFF"),("精选商品5-7折","SELECTED ITEMS 30%-50% OFF"),("新款部分7折到9折","SELECTED NEW ITEMS 10% TO 30% OFF"),("正价商品2件9折","10% OFF FOR 2 FULL-PRICE ITEMS"),("3件8折","20% OFF FOR 3"),("第2件半价","GET 50% OFF THE 2ND ITEM"),("组合优惠318元得3件","BUNDLE SALE 318 RMB GET 3 ITEMS"),("一口价衬衫999元3件","SHIRTS 999 RMB FOR 3 PIECES"),("每满1,000元减100元","SAVE 100 RMB FOR EVERY 1,000 RMB SPENT")])
def test_business_signatures_accept_equivalent_supported_wordings(cn,en):
    assert structure.parse(cn,en).aligned


@pytest.mark.parametrize("cn,en",[("精选商品5-7折","SELECTED ITEMS 20%-50% OFF"),("第2件半价","GET 50% OFF THE 3RD ITEM"),("组合优惠318元得3件","BUNDLE SALE 318 RMB GET 2 ITEMS")])
def test_business_signatures_do_not_hide_real_changed_facts(cn,en):
    assert not structure.parse(cn,en).aligned


def test_unsupported_multiple_phrases_are_not_paired_by_count_alone():
    doc=structure.parse("任意消费赠丝巾，任意消费赠帽子","RECEIVE A FREE HAT, RECEIVE A FREE SCARF")
    assert not doc.aligned
    assert doc.pairs==[(doc.text_cn,doc.text_en)]


@pytest.mark.parametrize("cn,en",[("88元入会正价产品享8.8折","JOIN FOR 88 RMB AND GET 12% OFF REGULAR-PRICED ITEMS"),("单价额外9折","EXTRA 10% OFF PER ITEM"),("精选商品单件8折","SELECTED ITEMS SINGLE ITEM 20% OFF")])
def test_membership_fee_and_per_item_do_not_become_wrong_buy_quantities(cn,en):
    assert structure.parse(cn,en).aligned


def test_changed_membership_fee_is_not_equivalent():
    assert not structure.parse("88元入会正价产品享8.8折","JOIN FOR 99 RMB AND GET 12% OFF REGULAR-PRICED ITEMS").aligned


def test_natural_condition_candidate_is_compared_without_shrinking_every_offer():
    laid=arrange("4折起，单笔消费满1,000元折上9折","UP TO 60% OFF, SPEND 1,000 RMB IN A SINGLE TRANSACTION AND GET EXTRA 10% OFF")
    assert not laid.fit.overflow
    assert laid.fit.blocks[1].cn_lines==["单笔消费满1,000元","折上9折"]
    assert laid.fit.blocks[0].cn_pt>=laid.fit.blocks[1].cn_pt>=24


def test_unusable_hint_metadata_does_not_break_valid_effective_copy():
    doc=structure.parse("2件折上8折","BUY 2 GET EXTRA 20% OFF",mechanics=[{"scope":["old"],"condition":{}},{"type":"percent_off","value":"not-a-number"}])
    assert doc.aligned and len(doc.hint_rejections)==2


def test_numeric_time_colon_is_not_removed_as_a_heading_separator():
    cn="10：00至12：00精选商品3折起"
    en="10:00 TO 12:00 SELECTED ITEMS UP TO 70% OFF"
    doc=structure.parse(cn,en)
    assert len(doc.groups)==1 and '10：00' in doc.groups[0].cn
    assert structure.content_key('10:00')!='1000'
    assert not tf.protected_breaks(cn,tf.balanced(cn,'cn',44,10))


def test_qualifier_colon_is_not_split_into_a_page_heading():
    cn="精选商品（适用型号：iPhone 15），2件折上8折"
    en="SELECTED ITEMS (FOR: IPHONE 15), BUY 2 GET EXTRA 20% OFF"
    doc=structure.parse(cn,en)
    assert doc.pairs[0][0].startswith('精选商品（适用型号：')


def test_source_coverage_preserves_numeric_and_qualifier_punctuation():
    assert structure.content_key("1,000元")!=structure.content_key("1000元")
    assert structure.content_key("（仅限：iPhone）")!=structure.content_key("（仅限iPhone）")
    assert structure.content_key("A，B")==structure.content_key("AB")


def test_local_chinese_scope_is_kept_even_when_english_uses_passive_word_order():
    doc=structure.parse("正价商品2件9折，精选商品3件8折","10% OFF FOR 2 FULL-PRICE ITEMS, SELECTED ITEMS BUY 3 GET 20% OFF")
    assert doc.aligned
    assert [g.scope for g in doc.offers]==['正价商品','精选商品']
    assert doc.offers[0].parallel_key!=doc.offers[1].parallel_key


def test_long_model_qualifier_competes_with_two_readable_scope_lines():
    laid=arrange("精选商品（仅iPhone 15/iPhone 16系列），2件6.5折，3件6折","SELECTED ITEMS FOR IPHONE 15/IPHONE 16 SERIES, BUY 2 GET 35% OFF, BUY 3 GET 40% OFF")
    assert not laid.fit.overflow
    scope=laid.fit.blocks[0]
    assert scope.cn_pt>24 and len(scope.cn_lines)<=2
    assert not tf.protected_breaks(laid.pairs[0][0],scope.cn_lines)
    assert 'iPhone 15' in ''.join(scope.cn_lines) and 'iPhone 16' in ''.join(scope.cn_lines)


def test_manual_item_delimiters_do_not_hide_a_real_discount_conflict():
    cn = "精选商品,2件折上9折,3件折上8.8折"
    en = "SELECTED ITEMS，BUY 2 GET EXTRA 10% OFF，BUY 3 GET EXTRA 20% OFF"
    document = structure.parse(cn, en)
    assert not document.aligned and "bilingual" in document.issues
    assert document.pairs == [(cn, en)]


def test_overview_pairing_and_pop_facts_agree_for_fullwidth_decimal_and_percentage():
    rows = [("精选商品", "SELECTED ITEMS"), ("2件折上9折", "BUY 2 GET EXTRA 10% OFF"),
            ("3件折上8．8折", "BUY 3 GET EXTRA 12％ OFF")]
    cn = "，".join(c for c, _ in rows)
    en = ", ".join(e for _, e in rows)
    # Overview already sees three pairs here; the independent POP fact check must not collapse them.
    assert structure.offer_pairs(cn, en) == (rows, True)
    document = structure.parse(cn, en)
    assert document.aligned and document.pairs == rows
    assert tf.protected_breaks(rows[-1][0], ["3件折上8．", "8折"])
    assert tf.protected_breaks(rows[-1][1], ["BUY 3 GET EXTRA 12％", "OFF"])


BOGNER_CN = "2件9折，3件8.5折，全场商品，满3,000元减300元（正价产品使用），现场更有一口价产品低于5折"
BOGNER_EN = ("BUY 2 GET 10% OFF, BUY 3 GET 15% OFF, ALL ITEMS, SPEND 3,000 RMB AND SAVE 300 RMB ON CURRENT SEASON BESTSELLERS, "
             "MORE FIXED-PRICED ITEMS AVAILABLE IN STORE BELOW 50% OF THE ORIGINAL PRICE")
THANN_CN = "全场4折起，特惠手霜礼盒150元，香薰包特价60元1个，正价商品2件8折，再叠享购物满赠"
THANN_EN = ("ALL ITEMS UP TO 60% OFF, SPECIAL OFFER HAND CREAM GIFT SETS AT 150 RMB, AROMATHERAPY SACHETS AT 60 RMB EACH, "
            "CURRENT SEASON BESTSELLERS BUY 2 GET 20% OFF, ADDITIONAL FREE GIFT WITH PURCHASE")


def test_bogner_keeps_tiers_and_price_ceiling_and_targets_the_scope_notice():
    doc = structure.parse(BOGNER_CN, BOGNER_EN)
    assert doc.itemized and not doc.aligned
    assert len(doc.review_copy) == 1
    assert "全场商品" in doc.review_copy[0][0] and "（正价产品使用）" in doc.review_copy[0][0]
    assert doc.groups[0].parallel_key == doc.groups[1].parallel_key != ""
    assert doc.groups[-1].cn.endswith("低于5折") and "BELOW 50% OF THE ORIGINAL PRICE" in doc.groups[-1].en
    assert structure.compatible("一口价产品低于5折", "FIXED-PRICED ITEMS BELOW 50% OF THE ORIGINAL PRICE")
    assert not structure.compatible("一口价产品低于5折", "FIXED-PRICED ITEMS AT 50% OFF")
    assert not structure.compatible("一口价产品低于5折", "FIXED-PRICED ITEMS BELOW 40% OF THE ORIGINAL PRICE")
    assert next(g for g in doc.groups if g.cn == "（正价产品使用）").owner_id == doc.groups[3].id


@pytest.mark.parametrize('cn', [THANN_CN, THANN_CN.replace('150元','130元')])
def test_thann_keeps_supported_pairs_and_does_not_pair_unresolved_offers(cn):
    doc = structure.parse(cn, THANN_EN)
    assert doc.itemized and not doc.aligned
    assert doc.groups[0].en == "ALL ITEMS UP TO 60% OFF"
    assert any(g.cn.startswith("香薰") and g.en.endswith("60 RMB EACH") for g in doc.groups)
    assert not any(g.cn.startswith(("正价商品", "再叠享")) and g.en for g in doc.groups)
    hand_cream = next(g for g in doc.groups if g.cn.startswith("特惠手霜"))
    assert bool(hand_cream.en) == ('150元' in cn)
    assert any("再叠享购物满赠" == c for c, _ in doc.review_copy)
    assert [bool(g.cn) for g in doc.groups[-4:]] == [True, True, False, False]
    for language, source in (("cn", cn), ("en", THANN_EN)):
        assert structure.content_key(''.join(getattr(g,language) for g in doc.groups)) == structure.content_key(source)


@pytest.mark.parametrize(("cn", "en"), [(BOGNER_CN, BOGNER_EN), (THANN_CN, THANN_EN)])
def test_partial_layout_written_to_ppt_keeps_original_copy_with_specific_review(tmp_path, cn, en):
    from apps.pop.validation import check_written

    template = tmp_path / 'sample.pptx'
    template.write_bytes(make_template())
    deck = tmp_path / 'offers.pptx'
    [result] = build_deck(template, [Page('A brand', cn, en)], deck)
    assert result.itemized and not result.overflow
    assert result.plan['source_cn'] == cn and result.plan['source_en'] == en
    assert result.plan['review_copy'] and any(n.startswith('bilingual-detail:') for n in result.notes)
    if cn == BOGNER_CN:
        assert any('低于5折' in row['text'] for row in result.plan['lines'])
        assert tf.protected_breaks('低于5折', ['低', '于5折']) == ['低于5折']
    assert check_written(deck, [result.plan]) == []
