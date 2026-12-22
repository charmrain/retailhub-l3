"""YoY judgement (system design 7.3): rules first, the AI only when the rules can't decide."""

import json
from dataclasses import dataclass

import yaml
from django.conf import settings

from apps.ai.client import complete_json
from apps.ai.rules import compare_by_rules
from apps.ai.schemas import CompareOutput
from apps.ai.standardize import prompt_version

PROMPT_NAME = "compare_v1"
PROMPT_FILE = settings.BASE_DIR / "prompts" / f"{PROMPT_NAME}.md"
CASES_FILE = settings.BASE_DIR / "prompts" / "comparison_cases.yaml"


@dataclass
class CompareDecision:
    result: str  # stronger / similar / weaker / needs_review
    reason: str
    method: str  # rule / ai
    model: str = ""
    prompt_version: str = ""


def load_cases():
    return yaml.safe_load(CASES_FILE.read_text(encoding="utf-8"))["cases"]


def _render_cases(cases):
    return "\n".join(f"- 对照 Offer：{c['ly']}；当前 Offer：{c['ty']} → {c['result']}（{c['reason']}）" for c in cases)


def compare_offers(ty_text, ty_mechanics, ly_text, ly_mechanics, *, object_ref=""):
    if decided := compare_by_rules(ty_mechanics, ly_mechanics):
        result, reason = decided
        return CompareDecision(result=result, reason=reason, method="rule")

    system = PROMPT_FILE.read_text(encoding="utf-8").replace("{{CASES}}", _render_cases(load_cases()))
    version = prompt_version(PROMPT_NAME, system)
    user = json.dumps(
        {"last_year": {"text": ly_text, "mechanics": ly_mechanics}, "this_year": {"text": ty_text, "mechanics": ty_mechanics}},
        ensure_ascii=False,
    )
    answer = complete_json(
        "compare",
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        CompareOutput,
        prompt_version=version,
        object_ref=object_ref,
    )
    output = answer.data
    result = output.result if output.confidence == "high" else "needs_review"
    return CompareDecision(result=result, reason=output.reason, method="ai", model=answer.model, prompt_version=version)
