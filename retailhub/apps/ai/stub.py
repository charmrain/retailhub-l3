"""Offline stand-in for the AI service (AI_PROVIDER=stub), for local development and tests.

Its answers are deliberately plain - the input tidied up, nothing extracted - so
nobody mistakes stub output for a real model's work.
"""

import json


def respond(purpose, messages):
    content = messages[-1]["content"]
    if isinstance(content, list):  # text and pictures: the text part carries the payload
        content = next(part["text"] for part in content if part.get("type") == "text")
    payload = json.loads(content)
    if purpose == "standardize":
        text = " ".join(payload["offer_text"].split())
        return {
            "standardized_en": text[:1].upper() + text[1:],
            "standardized_cn": text,
            "mechanics": [],
            "tags": [],
            "ambiguities": [],
        }
    if purpose == "copy_feedback":
        return {"category": "case", "proposal": "离线桩仅核对结构，未进行真实归纳。", "applies": "仅测试",
                "excludes": "所有正式业务", "counterexample": "没有业务结论", "references": [1]}
    if purpose == "compare":
        # Never a verdict: anything compared offline goes to a person.
        return {"result": "similar", "reason": "离线桩不做判断，请人工确认", "confidence": "low"}
    if purpose == "pop_template_review":
        return {"problems": [], "overall": "离线桩不看图，请人工检查"}
    raise ValueError(f"The offline stub has no answer for purpose {purpose!r}")
