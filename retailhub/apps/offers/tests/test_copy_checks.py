import pytest
from django.utils.translation import override

from apps.offers.copy_checks import copy_condition_warnings


@pytest.mark.parametrize("copy", [
    "满800元折上8折，折后满800元折上9折（特例品除外）",  # same spend, different discount
    "满800元折上8折，新会员满1000元折上7折（特例品除外）",  # later tier
    "满800元折上8折，备注（折后满800元折上8折、特例品除外）",  # words inside an unrelated note
])
def test_conditions_must_belong_to_the_same_offer(copy):
    with override("en"):
        warnings = copy_condition_warnings("折后满800元再折上8折（特例品除外）", copy)
    assert warnings == [
        f"Chinese copy: check “满800元折上8折” — the store wording “{condition}” was not found for this offer."
        for condition in ("折后", "特例品除外")
    ]


@pytest.mark.parametrize(("source", "copy"), [
    ("折后满5,000元折上8.50折（特例品除外）", "折后满５０００元折上８．５折，特例品除外\n全场7折起"),
    ("折后满800元折上8折（特例品除外）", "满800元折上8折，会员满800元折上8折"),
    ("折后满800元折上8折，会员满800元折上8折", "满800元折上8折"),
    ("折后满800元折上8折（特例品除外）", "到店打卡有赠礼"),
    ("实付金额满800元折上9折", "满800元折上9折"),  # not the same basis as 折后
])
def test_supported_formatting_or_no_unambiguous_covered_condition(source, copy):
    assert copy_condition_warnings(source, copy) == []


def test_amount_paid_is_not_treated_as_the_same_wording_as_after_discount():
    warnings = copy_condition_warnings("折后满800元折上8折", "实付金额满800元折上8折")
    assert len(warnings) == 1 and "折后" in warnings[0]
