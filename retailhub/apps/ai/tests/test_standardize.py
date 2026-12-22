import json

import pytest

from apps.ai import stub
from apps.ai.schemas import Mechanic, StandardizeOutput
from apps.pop.pairs import item_mismatch
from apps.ai.standardize import (
    MAX_CN_CHARS,
    PROMPT_FILE,
    check_numbers,
    load_glossary,
    load_tags,
    prompt_version,
    standardize,
)

pytestmark = pytest.mark.django_db


def respond_with(monkeypatch, **answer):
    base = {
        "standardized_cn": "精选商品7折", "standardized_en": "SELECTED ITEMS 30% OFF",
        "mechanics": [], "tags": [], "ambiguities": [], "notes": [], "promote": True, "is_offer": True,
    }
    seen = []

    def respond(purpose, messages):
        seen.append(messages)
        return {**base, **answer}

    monkeypatch.setattr(stub, "respond", respond)
    return seen


def codes(result):
    return [flag["code"] for flag in result.flags]


# Prompt and reference files


def test_prompt_version_names_the_prompt_and_its_content():
    version = prompt_version("standardize_v3", "some prompt text")
    name, digest = version.split(":")
    assert (name, len(digest)) == ("standardize_v3", 8)
    assert version != prompt_version("standardize_v3", "changed prompt text")


def test_tags_come_from_the_tag_list():
    assert load_tags() == ["折扣", "多件优惠", "满减", "赠品", "会员专享"]


def test_glossary_is_the_pop_rule_list_with_retails_edits():
    terms = load_glossary()
    assert len(terms) == 25  # 23 existing terms + 秋冬款 and 年终庆 (2026-11-17)
    assert {"cn": "x件折上x折", "en": "BUY X GET EXTRA XX% OFF"} in terms
    assert any("正价系列" in term["cn"] and term["en"] == "CURRENT SEASON BESTSELLERS" for term in terms)
    assert {"cn": "组合优惠", "en": "SPECIAL OFFER SETS"} in terms


def test_unknown_mechanic_types_become_other():
    assert Mechanic(type="bundle_deal", value=10).type == "other"
    assert Mechanic(type="extra_percent_off", value=10).type == "extra_percent_off"


def test_an_offer_needs_both_texts_but_a_non_offer_does_not():
    with pytest.raises(ValueError):
        StandardizeOutput(standardized_cn="", standardized_en="")
    assert StandardizeOutput(standardized_cn="", standardized_en="", is_offer=False).is_offer is False


def test_prompt_carries_brand_text_glossary_and_tags(monkeypatch):
    seen = respond_with(monkeypatch)

    result = standardize("Joseph", "精选商品3折起，满3000-288")

    system, user = seen[0]
    assert "BUY X GET EXTRA XX% OFF" in system["content"] and "会员专享" in system["content"]
    assert "{{" not in system["content"]
    assert json.loads(user["content"]) == {"brand": "Joseph", "offer_text": "精选商品3折起，满3000-288"}
    assert result.prompt_version.startswith("standardize_v3:")


def test_v3_prompt_includes_wilsons_selected_items_rule_and_example(monkeypatch):
    original = "精选款2件折上9折，三件折上85折"
    seen = respond_with(monkeypatch)
    standardize("Wilson", original)

    system, user = seen[0]
    assert json.loads(user["content"])["offer_text"] == original
    assert "「精选款」统一写成「精选商品」" in system["content"]
    assert any("精选款" in t["cn"].split("/") and t["en"] == "SELECTED ITEMS" for t in load_glossary())
    lines = system["content"].splitlines()
    example_index = next(i for i, line in enumerate(lines) if line.startswith("输入：") and original in line)
    example = json.loads(lines[example_index + 1].removeprefix("输出："))
    assert example["standardized_cn"] == "精选商品，2件折上9折，3件折上8.5折"
    assert example["standardized_en"] == "SELECTED ITEMS, BUY 2 GET EXTRA 10% OFF, BUY 3 GET EXTRA 15% OFF"
    assert item_mismatch(example["standardized_cn"], example["standardized_en"]) is None


def test_every_example_in_the_prompt_passes_the_number_check():
    lines = PROMPT_FILE.read_text(encoding="utf-8").splitlines()
    inputs = [json.loads(line.removeprefix("输入：")) for line in lines if line.startswith("输入：")]
    outputs = [json.loads(line.removeprefix("输出：")) for line in lines if line.startswith("输出：")]
    assert len(inputs) == len(outputs) >= 5
    for given, answer in zip(inputs, outputs):
        if answer["is_offer"]:
            for text in (answer["standardized_cn"], answer["standardized_en"]):
                assert check_numbers(given["offer_text"], text, answer["notes"]) is None, (given, text)


def test_prompt_examples_include_retails_corrected_offers():
    text = PROMPT_FILE.read_text(encoding="utf-8")
    for corrected in (
        '"standardized_cn": "精选商品，3件9折，5件8折"',  # scope on its own line
        '"standardized_cn": "精选商品3折起，精选5折商品，1件折上9折，3件折上8.5折"',  # shared qualifier once
        '"standardized_en": "SELECTED ITEMS GET 30%-60% OFF"',  # verb GET
        '"standardized_cn": "精选商品，2件折上8.5折，3件折上7.5折"',  # scope added
    ):
        assert corrected in text


def test_every_example_in_the_prompt_pairs_chinese_and_english_item_by_item():
    lines = PROMPT_FILE.read_text(encoding="utf-8").splitlines()
    outputs = [json.loads(line.removeprefix("输出：")) for line in lines if line.startswith("输出：")]
    for answer in outputs:
        assert item_mismatch(answer["standardized_cn"], answer["standardized_en"]) is None, answer["standardized_cn"]


# Numbers, following the POP rules


@pytest.mark.parametrize(
    "original, standardized",
    [
        pytest.param("精选商品满1500减100", "SELECTED ITEMS SPEND 1,500 RMB AND SAVE 100 RMB", id="thousands separator"),
        pytest.param("精选商品3折起，2件折上85折", "SELECTED ITEMS UP TO 70% OFF, BUY 2 GET EXTRA 15% OFF", id="two-digit discount"),
        pytest.param("精选商品3折起，2件折上85折", "精选商品3折起，2件折上8.5折", id="two-digit discount in Chinese"),
        pytest.param("精选商品4-7折", "SELECTED ITEMS 30%-60% OFF", id="discount range"),
        pytest.param("指定新品七折  部分精选商品两件五折", "指定新品7折，部分精选商品2件5折", id="Chinese numerals"),
        pytest.param("精选产品低至五五折，满888再享折上9折", "精选产品低至5.5折，消费满888元再享折上9折", id="POP rule example 1"),
        pytest.param("正价商品第二件半价", "REGULAR-PRICED ITEMS 50% OFF THE 2ND ITEM", id="half price"),
        pytest.param("满3888送深睡零压枕", "SPEND 3,888 RMB AND RECEIVE A FREE ZERO-PRESSURE PILLOW", id="零 as a word"),
        pytest.param(
            "88元入会，正价产品享88折。部分产品一口价",
            "JOIN FOR 88 RMB, MEMBERS GET 12% OFF REGULAR-PRICED ITEMS, SELECTED FIXED-PRICED ITEMS",
            id="money vs discount, fixed price",
        ),
        pytest.param("精选商品5000折9；8000折8", "SELECTED ITEMS SPEND 5,000 RMB GET 10% OFF, SPEND 8,000 RMB GET 20% OFF", id="spend X get Y shorthand"),
        pytest.param(
            "全场2折起\n1、新会员，购买1000送手机支架\n2、含西装购物满3000，赠送西装套",
            "ALL ITEMS UP TO 80% OFF, NEW MEMBERS SPEND 1,000 RMB AND RECEIVE A FREE PHONE HOLDER, SPEND 3,000 RMB WITH A SUIT AND RECEIVE A FREE SUIT COVER",
            id="numbered list",
        ),
    ],
)
def test_pop_number_formats_are_not_flagged(original, standardized):
    assert check_numbers(original, standardized) is None


def test_changed_or_dropped_numbers_are_flagged():
    message = check_numbers("精选商品满1500减100", "SELECTED ITEMS SPEND 1,500 RMB AND SAVE 200 RMB")
    assert "缺少 100" in message and "多出 200" in message


def test_numbers_moved_to_notes_count_as_kept():
    original = "精选商品每满1,199元减100元（11/6-11/13）"
    standardized = "精选商品每满1,199元减100元"
    assert check_numbers(original, standardized) is not None
    assert check_numbers(original, standardized, ["活动日期 11/6-11/13"]) is None


# Review flags


def test_clean_offer_has_no_flags(monkeypatch):
    respond_with(monkeypatch, standardized_cn="精选商品满1,500元减100元", standardized_en="SELECTED ITEMS SPEND 1,500 RMB AND SAVE 100 RMB")
    assert standardize("G/Fore", "精选商品满1500减100").flags == []


def test_numbers_are_checked_in_both_languages(monkeypatch):
    respond_with(monkeypatch, standardized_cn="精选商品满1,500元减100元", standardized_en="SELECTED ITEMS SPEND 1,500 RMB AND SAVE 200 RMB")

    result = standardize("G/Fore", "精选商品满1500减100")

    assert codes(result) == ["number_mismatch"]
    assert result.flags[0]["message"].startswith("英文")


def test_unknown_tags_are_dropped(monkeypatch):
    respond_with(monkeypatch, tags=["折扣", "清仓", "折扣"])
    assert standardize("Joseph", "精选商品7折").output.tags == ["折扣"]


def test_ambiguities_become_flags(monkeypatch):
    respond_with(monkeypatch, ambiguities=["原文 '单价' 按 '单件' 理解"])
    assert codes(standardize("Ba&sh", "精选商品7折")) == ["ambiguous"]


def test_not_promoted_offer_is_flagged(monkeypatch):
    respond_with(monkeypatch, standardized_cn="全场7折起", standardized_en="ALL ITEMS UP TO 30% OFF", notes=["不宣传"], promote=False)

    result = standardize("Moncler", "全场7折起（不宣传）")

    assert codes(result) == ["not_promoted", "moved_to_notes"]
    assert result.output.promote is False


def test_non_offer_is_flagged_alone(monkeypatch):
    respond_with(monkeypatch, standardized_cn="", standardized_en="", is_offer=False, notes=["原文为 TBD"])
    assert codes(standardize("Nike", "TBD")) == ["not_an_offer"]


def test_chinese_and_english_with_different_item_counts_are_flagged(monkeypatch):
    respond_with(
        monkeypatch,
        standardized_cn="精选产品低至5.5折消费满888元再享折上9折",
        standardized_en="SELECTED ITEMS UP TO 45% OFF, SPEND 888 RMB AND GET EXTRA 10% OFF",
    )

    result = standardize("示例品牌", "精选产品低至五五折，满888再享折上9折")

    assert codes(result) == ["items_mismatch"]
    assert "中文 1 项、英文 2 项" in result.flags[0]["message"]


def test_added_scope_is_flagged(monkeypatch):
    respond_with(
        monkeypatch,
        standardized_cn="精选商品，2件折上8.5折，3件折上7.5折",
        standardized_en="SELECTED ITEMS, BUY 2 GET EXTRA 15% OFF, BUY 3 GET EXTRA 25% OFF",
    )

    result = standardize("Lululemon", "2件折上85折，3件折上7.5折")

    assert codes(result) == ["scope_added"]
    assert "精选商品" in result.flags[0]["message"]


@pytest.mark.parametrize("scope", ["精选商品", "精选款"])
def test_scope_from_the_original_is_not_flagged(monkeypatch, scope):
    respond_with(
        monkeypatch,
        standardized_cn="精选商品，3件9折，5件8折",
        standardized_en="SELECTED ITEMS, BUY 3 GET 10% OFF, BUY 5 GET 20% OFF",
    )
    assert standardize("Grvrgrove", f"{scope}3件9折，5件8折").flags == []


def test_long_chinese_copy_is_flagged(monkeypatch):
    respond_with(
        monkeypatch,
        standardized_cn="指定新品7折，部分精选商品2件5折，满800元减50元，满1,300元减100元",
        standardized_en="SELECTED NEW ITEMS 30% OFF, SELECTED ITEMS BUY 2 GET 50% OFF, SPEND 800 RMB AND SAVE 50 RMB, SPEND 1,300 RMB AND SAVE 100 RMB",
    )

    result = standardize("Li Ning", "指定新品七折  部分精选商品两件五折  满800-50  1300-100")

    assert codes(result) == ["too_long"]
    assert str(MAX_CN_CHARS) in result.flags[0]["message"]

# Retail's annotated W47-W48 feedback (2026-11-17), including the actual Rare failure.
@pytest.mark.parametrize(("cn", "en", "expected"), [
    ("精选商品3件折上8折，正价系列8.5折",
     "SELECTED ITEMS BUY 3 GET EXTRA 20% OFF, REGULAR-PRICED SERIES GET 15% OFF",
     "SELECTED ITEMS BUY 3 GET EXTRA 20% OFF, CURRENT SEASON BESTSELLERS GET 15% OFF"),
    ("正价商品7折", "FULL-PRICE ITEMS GET 30% OFF", "CURRENT SEASON BESTSELLERS GET 30% OFF"),
    ("正价产品7折", "regular-priced products GET 30% OFF", "CURRENT SEASON BESTSELLERS GET 30% OFF"),
    ("指定款，满6,000元减1,000元", "SPECIFIED STYLES, SPEND 6,000 RMB AND SAVE 1,000 RMB",
     "SELECTED ITEMS, SPEND 6,000 RMB AND SAVE 1,000 RMB"),
    ("25秋冬6折，26秋冬9折", "25 AUTUMN AND WINTER ITEMS GET 40% OFF, 26 AUTUMN AND WINTER ITEMS GET 10% OFF",
     "2025 AUTUMN AND WINTER COLLECTION GET 40% OFF, 2026 AUTUMN AND WINTER COLLECTION GET 10% OFF"),
    ("年终庆额外再享9.5折", "GET EXTRA 5% OFF DURING YEAR-END CELEBRATION", "GET EXTRA 5% OFF DURING EOY"),
    ("正价商品7折", "CURRENT SEASON BESTSELLERS GET 30% OFF", "CURRENT SEASON BESTSELLERS GET 30% OFF"),
    ("特价系列7折", "SPECIAL-PRICE SERIES GET 30% OFF", "SPECIAL-PRICE SERIES GET 30% OFF"),
])
def test_fixed_terms_are_enforced_on_new_ai_results(monkeypatch, cn, en, expected):
    respond_with(monkeypatch, standardized_cn=cn, standardized_en=en)
    result = standardize("Retail feedback", cn)
    expected_cn = "2025年秋冬6折，2026年秋冬9折" if cn == "25秋冬6折，26秋冬9折" else cn
    assert result.output.standardized_cn == expected_cn
    assert result.output.standardized_en == expected
    assert result.output.mechanics == []


def test_zero_discount_typo_is_flagged_without_inventing_money(monkeypatch):
    original = "精选商品消费满1000-00，上不封顶（特价商品除外）"
    respond_with(monkeypatch, standardized_cn="精选商品，满1,000元减0元",
                 standardized_en="SELECTED ITEMS, SPEND 1,000 RMB AND SAVE 0 RMB")
    result = standardize("MLB", original)
    assert any(f["code"] == "ambiguous" and "1000-00" in f["message"] for f in result.flags)
    assert "SAVE 0 RMB" in result.output.standardized_en
    assert "100元" not in result.output.standardized_cn


def test_regular_nonzero_spend_not_flagged_as_zero_typo(monkeypatch):
    respond_with(monkeypatch, standardized_cn="精选商品，满1,000元减100元",
                 standardized_en="SELECTED ITEMS, SPEND 1,000 RMB AND SAVE 100 RMB")
    result = standardize("MLB", "精选商品满1000-100")
    assert "ambiguous" not in codes(result)

@pytest.mark.parametrize(("cn", "en"), [
    ("特价商品7折", "REGULAR-PRICED ITEMS GET 30% OFF"),
    ("秋冬新品7折", "AUTUMN AND WINTER NEW COLLECTION GET 30% OFF"),
    ("精选商品7折", "UNSPECIFIED STYLES GET 30% OFF"),
])
def test_fixed_terms_do_not_infer_missing_chinese_scope_or_rewrite_other_phrases(cn, en):
    from apps.ai.standardize import normalize_fixed_terms
    assert normalize_fixed_terms(cn, en) == en


@pytest.mark.parametrize(("original", "cn", "en", "notes"), [
    ("25秋冬6折，26秋冬9折，满1000减100，部分款39折",
     "25秋冬6折，26秋冬9折，满1,000元减100元，部分款3.9折",
     "25 AUTUMN AND WINTER COLLECTION GET 40% OFF, 26 AUTUMN AND WINTER COLLECTION GET 10% OFF, SPEND 1,000 RMB AND SAVE 100 RMB, SELECTED ITEMS GET 61% OFF", []),
    ("日期：11.24-11.30\n25年秋冬6折，26年秋冬9折，全场满1000-100\n精选款3.9折（25春夏买断和24年及以前款）\n消费满5288送暖手宝",
     "25年秋冬6折，26年秋冬9折，全场，满1,000元减100元，精选商品3.9折（25春夏买断和24年及以前款），消费满5,288元送暖手宝",
     "25 AUTUMN AND WINTER COLLECTION GET 40% OFF, 26 AUTUMN AND WINTER COLLECTION GET 10% OFF, ALL ITEMS, SPEND 1,000 RMB AND SAVE 100 RMB, SELECTED ITEMS AT 61% OFF FOR 25 SPRING/SUMMER BUYOUT ITEMS AND STYLES FROM 24 AND EARLIER, SPEND 5,288 RMB AND RECEIVE A FREE HAND WARMER", ["活动日期 11.24-11.30"]),
])
def test_croquis_collection_years_in_both_languages_without_numeric_false_alarms(monkeypatch, original, cn, en, notes):
    seen = respond_with(monkeypatch, standardized_cn=cn, standardized_en=en, notes=notes,
                        ambiguities=["限定范围请核对"] if notes else [])
    result = standardize("Croquis", original)
    assert result.output.standardized_cn.startswith("2025年秋冬6折，2026年秋冬9折")
    assert result.output.standardized_en.startswith("2025 AUTUMN AND WINTER COLLECTION GET 40% OFF, 2026 AUTUMN AND WINTER COLLECTION GET 10% OFF")
    assert "四位年份" in seen[0][0]["content"]
    assert "number_mismatch" not in codes(result)
    assert result.output.notes == notes
    if notes:
        assert "（2025年春夏买断和2024年及以前款）" in result.output.standardized_cn
        assert "2025 SPRING/SUMMER BUYOUT ITEMS AND STYLES FROM 2024 AND EARLIER" in result.output.standardized_en
        assert "满5,288元送暖手宝" in result.output.standardized_cn and "ambiguous" in codes(result)


def test_collection_years_do_not_mask_repeated_qualifiers_or_non_year_numbers(monkeypatch):
    original = "25秋冬6折，精选款3.9折（25春夏买断）"
    assert check_numbers(original, "2025年秋冬6折，精选商品3.9折", moved=["25春夏买断"], language="cn")
    assert check_numbers(original, "2025年秋冬6折，精选商品3.9折（2026年春夏买断）", language="cn")
    assert check_numbers(original, "2025年秋冬6折，精选商品3.9折（2025年秋冬买断）", language="cn")
    assert check_numbers("买26件，型号X26", "买26件，型号X2026", language="cn")
    respond_with(monkeypatch, standardized_cn="26冬季6折，买26件（型号X26）",
                 standardized_en="26 WINTER COLLECTION GET 40% OFF, BUY 26 ITEMS (MODEL X26)")
    result = standardize("Croquis", "26 Winter 40% OFF, BUY 26 ITEMS (MODEL X26)")
    assert result.output.standardized_cn == "2026年冬季6折，买26件（型号X26）"
    assert result.output.standardized_en == "2026 WINTER COLLECTION GET 40% OFF, BUY 26 ITEMS (MODEL X26)"
    assert "number_mismatch" not in codes(result)
