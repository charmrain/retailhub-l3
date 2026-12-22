import json

import pytest

from apps.ai import stub
from apps.ai.compare import compare_offers, load_cases
from apps.ai.tests.test_rules import COACH_LY, COACH_TY

pytestmark = pytest.mark.django_db


def answer(monkeypatch, **reply):
    seen = []

    def respond(purpose, messages):
        seen.append((purpose, messages))
        return reply

    monkeypatch.setattr(stub, "respond", respond)
    return seen


def test_rules_decide_without_asking_the_ai(monkeypatch):
    seen = answer(monkeypatch, result="weaker", reason="x", confidence="high")

    decision = compare_offers("TY", COACH_TY, "LY", COACH_LY)

    assert (decision.result, decision.method) == ("stronger", "rule")
    assert seen == []


def test_ai_judges_when_the_rules_cannot(monkeypatch):
    answer(monkeypatch, result="weaker", reason="折扣变成赠品，力度下降", confidence="high")

    decision = compare_offers("Gift with purchase", [], "Selected items 20% off", [])

    assert (decision.result, decision.method, decision.model) == ("weaker", "ai", "stub")
    assert decision.reason == "折扣变成赠品，力度下降"
    assert decision.prompt_version.startswith("compare_v1:")


def test_low_confidence_goes_to_a_person(monkeypatch):
    answer(monkeypatch, result="stronger", reason="机制不同，难以比较", confidence="low")
    assert compare_offers("A", [], "B", []).result == "needs_review"


def test_prompt_carries_the_cases_and_both_offers(monkeypatch):
    seen = answer(monkeypatch, result="similar", reason="力度相近", confidence="high")

    compare_offers("Buy 2 items and enjoy 25% off", [], "Full-price items 20% off", [])

    purpose, (system, user) = seen[0]
    assert purpose == "compare"
    assert load_cases()[0]["ty"] in system["content"] and "{{CASES}}" not in system["content"]
    assert json.loads(user["content"]) == {
        "last_year": {"text": "Full-price items 20% off", "mechanics": []},
        "this_year": {"text": "Buy 2 items and enjoy 25% off", "mechanics": []},
    }


def test_offline_stub_never_gives_a_verdict():
    assert compare_offers("A", [], "B", []).result == "needs_review"
