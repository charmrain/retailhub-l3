import pytest

from apps.ai.rules import compare_by_rules


def m(kind, value, unit="%", **extra):
    return {"type": kind, "value": value, "unit": unit, "is_up_to": False, "scope": None, "condition": None, **extra}


COACH_LY = [m("percent_off", 50, is_up_to=True), m("extra_percent_off", 10, condition="buy 2")]
COACH_TY = [m("percent_off", 50, is_up_to=True), m("extra_percent_off", 20, condition="buy 2")]


def test_higher_numbers_with_the_same_mechanics_are_stronger():
    assert compare_by_rules(COACH_TY, COACH_LY) == ("stronger", "额外折扣（buy 2）由 10% 提高到 20%")


def test_lower_numbers_are_weaker():
    result, reason = compare_by_rules(COACH_LY, COACH_TY)
    assert result == "weaker"
    assert "由 20% 降到 10%" in reason


def test_identical_offers_are_similar_in_any_order():
    assert compare_by_rules(COACH_TY, list(reversed(COACH_TY))) == ("similar", "机制和力度都与对照 Offer 相同")


def test_amounts_compare_in_cny():
    ty = [m("amount_off", 300, unit="CNY", condition="spend 2000")]
    ly = [m("amount_off", 200, unit="CNY", condition="spend 2000")]
    assert compare_by_rules(ty, ly) == ("stronger", "立减金额（spend 2000）由 CNY 200 提高到 CNY 300")


@pytest.mark.parametrize(
    "ty, ly",
    [
        pytest.param([m("percent_off", 60, is_up_to=True), m("extra_percent_off", 5, condition="buy 2")], COACH_LY, id="one up, one down"),
        pytest.param([m("gift", None, unit=None)], [m("gift", None, unit=None)], id="gifts"),
        pytest.param([m("extra_percent_off", 10, condition="buy 3")], [m("extra_percent_off", 10, condition="buy 2")], id="other condition"),
        pytest.param([m("percent_off", None)], [m("percent_off", 20)], id="missing value"),
        pytest.param([m("percent_off", 20)], [], id="nothing last year"),
        pytest.param([m("percent_off", 20), m("gift", None, unit=None)], [m("percent_off", 20)], id="extra mechanic"),
    ],
)
def test_unclear_cases_are_left_to_the_ai(ty, ly):
    assert compare_by_rules(ty, ly) is None
