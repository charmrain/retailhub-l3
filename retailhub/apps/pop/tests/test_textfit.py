import pytest

from apps.pop.textfit import two_offers, Level, Spec, balanced, fit_pairs, roles, width_cm, wrap

WIDTH, HEIGHT = 16.0, 12.5  # the bundled A4 template's copy area


@pytest.fixture
def spec():
    return Spec(cn_max_pt=44, en_ratio=0.45)


def test_a_single_short_offer_grows_to_fill_the_width(spec):
    fit = fit_pairs([("全场7折起", "ALL ITEMS UP TO 30% OFF")], WIDTH, HEIGHT, spec)

    assert fit.blocks[0].cn_lines == ["全场7折起"] and not fit.overflow
    assert fit.cn_pt == 66  # 1.5 x the template's headline size (44 pt), well within the width


def test_a_template_that_shows_a_single_offer_keeps_its_size(spec):
    sized = Spec(cn_max_pt=72, en_ratio=0.4, single_max_pt=72)  # Retail's p11: 低至4折起 at 72 pt

    assert fit_pairs([("7折", "30% OFF")], WIDTH, HEIGHT, sized).cn_pt == 72


def test_a_long_single_offer_takes_two_lines_at_a_natural_break(spec):
    fit = fit_pairs([("任意消费即送限量帆布袋一个", "GET A FREE CANVAS BAG WITH ANY PURCHASE")], WIDTH, HEIGHT, spec)

    assert fit.blocks[0].cn_lines == ["任意消费即送", "限量帆布袋一个"]
    one_line = next(size for size in range(115, 1, -1) if width_cm("任意消费即送限量帆布袋一个", "cn", size) <= WIDTH * 0.92)
    assert fit.cn_pt >= 1.25 * one_line


def test_english_size_follows_the_chinese_size(spec):
    fit = fit_pairs([("全场7折起", "ALL ITEMS UP TO 30% OFF")], WIDTH, HEIGHT, spec)
    assert fit.en_pt == round(fit.cn_pt * 0.45)


def test_many_items_shrink_to_fit_the_copy_area(spec):
    # Five pairs: a heading plus four items, the most in Retail's November campaign (Ba&sh).
    pairs = [(f"{n}件折上{9 - n * 0.5:g}折", f"BUY {n} GET EXTRA {n * 5}% OFF") for n in range(1, 6)]
    fit = fit_pairs(pairs, WIDTH, HEIGHT, spec)
    assert fit.cn_pt < 44
    assert not fit.overflow
    assert fit.height_cm <= HEIGHT


def test_bold_text_is_measured_wider(spec):
    text = "SELECTED ITEMS UP TO 70% OFF"
    assert width_cm(text, "latin", 20, bold=True) > width_cm(text, "latin", 20)
    bold = fit_pairs([("精选商品3折起" * 2, text)], WIDTH, HEIGHT, Spec(cn_max_pt=44, en_ratio=0.45, cn_bold=True))
    regular = fit_pairs([("精选商品3折起" * 2, text)], WIDTH, HEIGHT, spec)
    assert len(bold.blocks[0].cn_lines) >= len(regular.blocks[0].cn_lines)


def test_a_small_sample_size_is_also_the_smallest_size():
    fit = fit_pairs([("满" + "1" * 200 + "元", "X" * 300)], WIDTH, HEIGHT, Spec(cn_max_pt=20, en_ratio=0.5))
    assert fit.cn_pt == 20


def test_chinese_wraps_by_character_and_keeps_numbers_whole():
    text = "精选商品3折起，单件折上9折，2件折上8.5折，3件折上8折，满5,000元再减500元"
    lines = wrap(text, "cn", 44, 16.0)
    assert len(lines) > 1
    assert "".join(lines) == text
    assert all(width_cm(line, "cn", 44) <= 16.0 for line in lines)
    assert not any(line.startswith("，") for line in lines)
    assert any("5,000" in line for line in lines)


def test_english_wraps_on_words():
    text = "SPEND 3,000 RMB AND SAVE 288 RMB, SPEND 5,000 RMB AND SAVE 588 RMB"
    lines = wrap(text, "latin", 20, 10.0)
    assert len(lines) > 1
    assert " ".join(lines) == text


def test_copy_that_cannot_fit_is_flagged(spec):
    fit = fit_pairs([("满" + "1" * 200 + "元", "X" * 300)], WIDTH, HEIGHT, spec)
    assert fit.overflow
    assert fit.cn_pt == spec.cn_min_pt


def test_a_short_item_stays_on_one_line_rather_than_at_the_largest_size():
    spec = Spec(cn_max_pt=115, en_ratio=0.2)  # Retail's orange template: a 115 pt hero line
    fit = fit_pairs([("全场7折起", "ALL ITEMS UP TO 30% OFF")], WIDTH, HEIGHT, spec)

    assert fit.blocks[0].cn_lines == ["全场7折起"]
    assert 0.6 * 115 <= fit.cn_pt < 115


def test_long_items_still_wrap_when_one_line_would_be_tiny():
    fit = fit_pairs([("实付满3,300元赠丝巾或帽子1件，折后满5,500元立减500元再送礼品", "SPEND 3,300 RMB GET A FREE SCARF")], WIDTH, HEIGHT, Spec(cn_max_pt=60, en_ratio=0.4))

    assert len(fit.blocks[0].cn_lines) > 1


def test_no_character_is_left_alone_on_the_last_line():
    text = "精选商品全场3折起"  # at 60 pt in 16 cm: "精选商品全场3折" then "起" alone
    greedy, kept = wrap(text, "cn", 60, 16.0), balanced(text, "cn", 60, 16.0)

    assert len(kept[-1]) > 2
    assert "".join(kept) == text
    assert not any(line in ("折", "起", "元") for line in greedy+kept)
    assert "".join(kept) == text and len(kept) == len(greedy)


def test_no_english_word_is_left_alone_on_the_last_line():
    text = "SPEND 3,000 RMB AND SAVE 288 RMB"
    width = width_cm("SPEND 3,000 RMB AND SAVE 288", "latin", 20) + 0.1  # greedy: "... 288" then "RMB" alone

    assert all(line not in ("RMB", "OFF") for line in wrap(text, "latin", 20, width))
    assert " " in balanced(text, "latin", 20, width)[-1]


TIERED = Spec(cn_max_pt=40, en_ratio=0.4, levels={"hero": Level(1.5, 0.45), "heading": Level(0.8, 0.45)})


def test_items_take_their_levels():
    assert roles([("全场7折起", "x")]) == ["hero"]  # one item: the hero
    assert roles([("全场2折起", "x"), ("2件8折", "y")]) == ["hero", "body"]  # first with figures
    assert roles([("精选商品", "x"), ("2件8折", "y"), ("3件7折", "z")]) == ["heading", "body", "body"]
    assert roles([("以下折扣任选其一", "x"), ("满1,000元减100元", "y")]) == ["heading", "body"]
    # A note in brackets is no heading, however short.
    assert roles([("满999元送门票一张", "x"), ("（数量有限 送完即止）", "")]) == ["hero", "note"]  # fine print
    # Parallel offers keep one size: the first of them is no hero (Retail, 2026-11-09).
    assert roles([("2件折上9折", "x"), ("3件折上8.5折", "y")]) == ["body", "body"]
    assert roles([("满1,000元减100元", "x"), ("满2,000元减250元", "y")]) == ["body", "body"]
    assert roles([("满1,800元折上8折", "x"), ("满2,500元折上7.5折", "y")]) == ["body", "body"]
    assert roles([("2.5折起", "x"), ("2件折上8折", "y"), ("3件折上7折", "z")]) == ["hero", "body", "body"]  # a headline
    assert roles([("全场2件折上8.8折", "x"), ("任意消费即送奥索卡的专属布包", "y")]) == ["hero", "body"]  # a discount above gifts


def test_hero_and_heading_keep_their_share_of_the_body_size():
    fit = fit_pairs([("全场2折起", "UP TO 80% OFF"), ("精选商品", "SELECTED ITEMS"), ("2件折上8折", "BUY 2 GET 20% OFF")], 17.0, 20.0, TIERED)

    hero, heading, body = fit.blocks
    assert (hero.role, heading.role, body.role) == ("hero", "heading", "body")
    assert (body.cn_pt, hero.cn_pt, heading.cn_pt) == (40, 60, 32)
    assert (hero.en_pt, body.en_pt) == (27, 16)


def test_when_it_doesnt_fit_all_levels_shrink_together():
    many = [("全场2折起", "UP TO 80% OFF")] + [(f"{n}件折上{9 - n}折", f"BUY {n} GET EXTRA {n}0% OFF") for n in range(2, 7)]
    fit = fit_pairs(many, 17.0, 14.0, TIERED)

    hero, body = fit.blocks[0], fit.blocks[1]
    assert body.cn_pt < 40 and not fit.overflow
    assert hero.cn_pt == round(body.cn_pt * 1.5)


def test_a_long_item_shrinks_on_its_own_to_stay_on_one_line():
    fit = fit_pairs([("2件折上9折", "BUY 2"), ("折后消费满5,500元立减500元", "SPEND 5,500 RMB SAVE 500 RMB")], 17.0, 20.0, Spec(cn_max_pt=48, en_ratio=0.4))

    short, long = fit.blocks
    assert len(long.cn_lines) == 1
    assert 0.8 * short.cn_pt <= long.cn_pt < short.cn_pt  # only the long one got smaller



def test_scope_lines_are_subtitles_and_only_a_discount_heads_the_page():
    assert roles([("精选商品（仅iPhone 15/iPhone 16系列）", "x"), ("2件6.5折", "y"), ("3件6折", "z")]) == ["heading", "body", "body"]
    assert roles([("精选商品3折起", "x"), ("精选5折商品", "y"), ("1件折上9折", "z"), ("3件折上8.5折", "w")]) == [
        "hero", "heading", "body", "body"]
    assert roles([("88元入会", "x"), ("正价产品享8.8折", "y")]) == ["body", "body"]  # a membership fee is no headline


def test_parallel_offers_shrink_together(spec):
    pairs = [("满1,000元减100元", "a"), ("满5,000元减800元", "b"), ("满10,000元减2,000元再送限量礼盒", "c")]

    fit = fit_pairs(pairs, WIDTH, HEIGHT, spec)

    assert len({block.cn_pt for block in fit.blocks}) == 1  # the long one doesn't shrink alone


def test_a_note_is_fine_print_under_its_offer(spec):
    fit = fit_pairs([("满999元送门票一张", "SPEND 999 RMB GET 1 TICKET"), ("（数量有限，送完即止）", "")], WIDTH, HEIGHT, spec)

    offer, note = fit.blocks
    assert (note.role, note.cn_pt, note.en_lines) == ("note", offer.en_pt, [])


def test_no_line_break_inside_brackets():
    group = "（仅iPhone 15/iPhone 16系列）"
    width = width_cm(group, "cn", 36) + 0.5  # the bracket fits a line; the whole doesn't

    assert wrap("精选商品" + group, "cn", 36, width) == ["精选商品", group]


def test_two_offers_in_one_item_are_found():
    assert two_offers("满10,000元减2,000元再送限量礼盒")
    assert not two_offers("实付满3,300元赠丝巾或帽子1件") and not two_offers("单笔消费满3件，享额外9折")



def test_the_space_between_chinese_and_figures_is_measured():
    # LibreOffice (the previews) puts a quarter em between Chinese and figures: 精选商品 4 折起
    plain = width_cm("精选商品", "cn", 40) + width_cm("4", "cn", 40) + width_cm("折起", "cn", 40)

    assert width_cm("精选商品4折起", "cn", 40) == pytest.approx(plain + 2 * 0.25 * 40 * 2.54 / 72, abs=0.05)


def test_a_single_offer_stays_within_retails_widest_line():
    spec = Spec(cn_max_pt=31, en_ratio=0.5, levels={"hero": Level(1.54, 0.5)}, line_cm=13.25)

    fit = fit_pairs([("精选商品2件折上9折", "SELECTED ITEMS BUY 2 GET EXTRA 10% OFF")], 17.0, 12.0, spec)

    assert fit.blocks[0].cn_lines == ["精选商品2件折上9折"]
    assert width_cm("精选商品2件折上9折", "cn", fit.cn_pt) <= 13.25 < width_cm("精选商品2件折上9折", "cn", fit.cn_pt + 2)


def test_short_offers_grow_on_a_one_page_template_as_wide_as_retails_body_lines():
    # Leo's template: a 48 pt headline over 31 pt body lines 13.25 cm wide. Short tiers grow, up to the
    # headline size, as long as they stay as narrow as Retail's body lines.
    grows = Spec(cn_max_pt=31, en_ratio=0.5, levels={"hero": Level(1.54, 0.5)}, line_cm=13.25, body_line_cm=13.25)
    pairs = [("3件8.8折", "BUY 3 GET 12% OFF"), ("4件8折", "BUY 4 GET 20% OFF")]

    fit = fit_pairs(pairs, 17.0, 14.0, grows)

    assert [block.cn_pt for block in fit.blocks] == [48, 48]  # parallel tiers, at the headline size
    learned = Spec(cn_max_pt=31, en_ratio=0.5, levels={"hero": Level(1.54, 0.5)}, line_cm=13.25)  # no body_line_cm
    assert [block.cn_pt for block in fit_pairs(pairs, 17.0, 14.0, learned).blocks] == [31, 31]


def test_natural_breaks_keep_one_offer_together():
    from apps.pop.textfit import natural_halves

    assert natural_halves("精选商品1件折上再8.5折") is None  # 再8.5折 is the same discount
    assert natural_halves("满10,000元减2,000元再送限量礼盒")[1].endswith("再送限量礼盒")
    assert natural_halves("精选计价类黄金每克立减140元") == ["精选计价类黄金每克", "立减140元"]
    assert natural_halves("精选商品2件折上9折") is None



def test_a_long_bracket_stays_whole_on_a_narrow_page_down_to_the_smallest_size():
    # Leo's template with the copy narrowed to 14 cm on the trial page: at 60% the bracket is still
    # too wide (13.9 cm), so the line goes on shrinking (not below 24 pt) instead of breaking it.
    spec = Spec(cn_max_pt=44, en_ratio=0.5)
    pairs = [("精选商品（仅iPhone 15/iPhone 16系列）", "SELECTED ITEMS FOR IPHONE 15/IPHONE 16 SERIES"),
             ("2件6.5折", "BUY 2 GET 35% OFF"), ("3件6折", "BUY 3 GET 40% OFF")]

    fit = fit_pairs(pairs, 14.0, 16.0, spec)

    scope = fit.blocks[0]
    assert any(line.startswith("（仅") and line.endswith("系列）") for line in scope.cn_lines) or         scope.cn_lines == ["精选商品（仅iPhone 15/iPhone 16系列）"]
    assert scope.cn_pt >= 24



def test_a_big_hero_leaves_no_more_room_under_it_than_a_quarter_over_the_next_items_size():
    from apps.pop.textfit import Block, space_before

    spec = Spec(cn_max_pt=45, en_ratio=0.4, pair_gap_ratio=0.78)
    hero = Block(["全场5折起"], [], "hero", 89, 30, "全场5折起")
    body = Block(["精选商品4件折上9折"], [], "body", 45, 18, "精选商品4件折上9折")
    tier = Block(["3件8折"], [], "body", 45, 18, "3件8折")

    assert space_before([hero, body], 1, spec) == pytest.approx(0.78 * 1.25 * 45 * 2.54 / 72)  # not 0.78 x 89 pt
    assert space_before([body, tier], 1, spec) == pytest.approx(0.78 * 45 * 2.54 / 72)  # same size: as before
    small_hero = Block(["全场2折起"], [], "hero", 48, 20, "全场2折起")
    low = Block(["单笔消费满3件"], [], "body", 31, 13, "单笔消费满3件")
    assert space_before([small_hero, low], 1, spec) == pytest.approx(0.78 * 1.25 * 31 * 2.54 / 72)  # 1.06 cm; Retail 1.41
