import pytest

from apps.pop.pairs import scope_on_own_line, item_mismatch, offer_pairs


def test_each_item_gets_its_own_pair():
    pairs, itemized = offer_pairs(
        "精选商品3折起，满3,000元减288元，满5,000元减588元",
        "SELECTED ITEMS UP TO 70% OFF, SPEND 3,000 RMB AND SAVE 288 RMB, SPEND 5,000 RMB AND SAVE 588 RMB",
    )
    assert itemized
    assert pairs == [
        ("精选商品3折起", "SELECTED ITEMS UP TO 70% OFF"),
        ("满3,000元减288元", "SPEND 3,000 RMB AND SAVE 288 RMB"),
        ("满5,000元减588元", "SPEND 5,000 RMB AND SAVE 588 RMB"),
    ]


def test_choose_one_heading_becomes_its_own_pair():
    pairs, _ = offer_pairs(
        "以下折扣任选其一：2件折上8.8折，3件折上8折",
        "CHOOSE ONE OF THE FOLLOWING OFFERS: BUY 2 GET EXTRA 12% OFF, BUY 3 GET EXTRA 20% OFF",
    )
    assert pairs[0] == ("以下折扣任选其一", "CHOOSE ONE OF THE FOLLOWING OFFERS")
    assert len(pairs) == 3


def test_different_item_counts_keep_the_copy_whole():
    pairs, itemized = offer_pairs("全场7折起，会员再享9.5折", "ALL ITEMS UP TO 30% OFF")
    assert (pairs, itemized) == ([("全场7折起，会员再享9.5折", "ALL ITEMS UP TO 30% OFF")], False)


def test_thousands_separators_are_not_split_points():
    pairs, _ = offer_pairs("满1,500元减100元", "SPEND 1,500 RMB AND SAVE 100 RMB")
    assert pairs == [("满1,500元减100元", "SPEND 1,500 RMB AND SAVE 100 RMB")]


def test_trailing_full_stops_are_dropped():
    assert offer_pairs("全场7折起。", "ALL ITEMS UP TO 30% OFF.")[0] == [("全场7折起", "ALL ITEMS UP TO 30% OFF")]


def test_item_counts_that_match_need_no_message():
    assert item_mismatch("以下折扣任选其一：2件折上8.8折，3件折上8折",
                         "CHOOSE ONE OF THE FOLLOWING OFFERS: BUY 2 GET EXTRA 12% OFF, BUY 3 GET EXTRA 20% OFF") is None


def test_item_counts_that_differ_are_named():
    message = item_mismatch("全场7折起，会员再享9.5折", "ALL ITEMS UP TO 30% OFF")
    assert "中文 2 项、英文 1 项" in message and "整段排版" in message


def test_empty_copy_is_not_a_mismatch():
    assert item_mismatch("", "ALL ITEMS UP TO 30% OFF") is None



def test_brackets_stay_whole_and_notes_go_under_their_offer():
    pairs, itemized = offer_pairs("实付满3,300元赠丝巾或帽子1件（数量有限，送完即止）", "SPEND 3,300 RMB GET A FREE SCARF OR HAT")

    assert itemized
    assert pairs == [("实付满3,300元赠丝巾或帽子1件", "SPEND 3,300 RMB GET A FREE SCARF OR HAT"), ("（数量有限，送完即止）", "")]


def test_a_note_of_its_own_and_an_english_note_dont_count_as_items():
    pairs, itemized = offer_pairs("满999元送门票一张，（数量有限，送完即止）", "SPEND 999 RMB GET 1 TICKET, (WHILE STOCKS LAST)")

    assert itemized and pairs == [("满999元送门票一张", "SPEND 999 RMB GET 1 TICKET (WHILE STOCKS LAST)"), ("（数量有限，送完即止）", "")]
    assert item_mismatch("满999元送门票一张，（数量有限，送完即止）", "SPEND 999 RMB GET 1 TICKET") is None


def test_a_scope_keeps_its_brackets_and_is_no_scope_problem():
    pairs, _ = offer_pairs("精选商品（仅iPhone 15/iPhone 16系列），2件6.5折，3件6折",
                           "SELECTED ITEMS FOR IPHONE 15/IPHONE 16 SERIES, BUY 2 GET 35% OFF, BUY 3 GET 40% OFF")

    assert pairs[0] == ("精选商品（仅iPhone 15/iPhone 16系列）", "SELECTED ITEMS FOR IPHONE 15/IPHONE 16 SERIES")
    assert not scope_on_own_line(pairs)


@pytest.mark.parametrize("cn_separator,en_separator", [(",", ","), ("，", "，"), ("；", "；"), (",  ", ",")])
def test_manual_separators_do_not_require_a_space_or_one_keyboard_mode(cn_separator, en_separator):
    expected = [
        ("精选商品", "SELECTED ITEMS"),
        ("2件折上9折", "BUY 2 GET EXTRA 10% OFF"),
        ("3件折上8.8折", "BUY 3 GET EXTRA 12% OFF"),
    ]
    cn = cn_separator.join(c for c, _ in expected)
    en = en_separator.join(e for _, e in expected)
    assert offer_pairs(cn, en) == (expected, True)
    assert item_mismatch(cn, en) is None


@pytest.mark.parametrize("amount_comma", [",", "，"])
def test_manual_item_delimiters_do_not_split_thousands_or_bracketed_details(amount_comma):
    amount = f"满10{amount_comma}500元减1{amount_comma}000元"
    cn = f"精选商品（仅衬衫,外套）,{amount}"
    en = "SELECTED ITEMS (SHIRTS,JACKETS ONLY),SPEND 10,500 RMB AND SAVE 1,000 RMB"
    assert offer_pairs(cn, en) == ([
        ("精选商品（仅衬衫,外套）", "SELECTED ITEMS (SHIRTS,JACKETS ONLY)"),
        (amount, "SPEND 10,500 RMB AND SAVE 1,000 RMB"),
    ], True)
