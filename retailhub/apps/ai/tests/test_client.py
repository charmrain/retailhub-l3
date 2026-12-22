import json

import httpx
import pytest
from pydantic import BaseModel

from apps.ai.client import AIError, complete_json
from apps.ai.models import AICallLog
from apps.ai.schemas import StandardizeOutput

pytestmark = pytest.mark.django_db

MESSAGES = [{"role": "system", "content": "Reply in JSON."}, {"role": "user", "content": '{"q": "hi"}'}]


class Answer(BaseModel):
    answer: str


@pytest.fixture
def openai(settings):
    settings.AI_PROVIDER = "openai"
    settings.AI_BASE_URL = "https://ai.test/v1"
    settings.AI_API_KEY = "sk-test"
    settings.AI_MODEL = "test-model"
    settings.AI_RETRIES = 1


def chat_response(content, status=200):
    body = {"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 12, "completion_tokens": 5}}
    return httpx.Response(status, json=body)


def call(handler):
    return complete_json(
        "test", MESSAGES, Answer, prompt_version="test_v1:abcd1234", object_ref="submission:1",
        transport=httpx.MockTransport(handler),
    )


def test_successful_call_is_parsed_and_logged(openai):
    seen = []

    def handler(request):
        seen.append(request)
        return chat_response('{"answer": "ok"}')

    result = call(handler)

    assert (result.data.answer, result.model) == ("ok", "test-model")
    request = seen[0]
    body = json.loads(request.content)
    assert str(request.url) == "https://ai.test/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer sk-test"
    assert (body["model"], body["temperature"], body["response_format"]) == ("test-model", 0, {"type": "json_object"})
    log = AICallLog.objects.get()
    assert (log.status, log.tokens_in, log.tokens_out) == (AICallLog.Status.SUCCESS, 12, 5)
    assert (log.object_ref, log.prompt_version, log.request) == ("submission:1", "test_v1:abcd1234", MESSAGES)


def test_invalid_answer_is_retried_once(openai):
    answers = iter(["not json", '{"answer": "ok"}'])

    result = call(lambda request: chat_response(next(answers)))

    assert result.data.answer == "ok"
    assert list(AICallLog.objects.order_by("attempt").values_list("status", flat=True)) == ["invalid", "success"]


def test_gives_up_after_the_retry(openai):
    with pytest.raises(AIError, match="2 次"):
        call(lambda request: chat_response('{"wrong": 1}'))
    assert AICallLog.objects.filter(status=AICallLog.Status.INVALID).count() == 2


def test_timeouts_and_rate_limits_are_retried(openai):
    responses = iter([httpx.ReadTimeout("slow"), httpx.Response(429), chat_response('{"answer": "ok"}')])

    def handler(request):
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        return response

    with pytest.raises(AIError):
        call(handler)  # 2 attempts: timeout, then 429
    assert AICallLog.objects.filter(status=AICallLog.Status.ERROR).count() == 2
    assert call(handler).data.answer == "ok"


def test_rejected_requests_are_not_retried(openai):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(401, json={"error": "bad key"})

    with pytest.raises(AIError, match="HTTP 401"):
        call(handler)
    assert len(calls) == 1


def test_provider_must_be_configured(settings):
    settings.AI_PROVIDER = ""
    with pytest.raises(AIError, match="AI_PROVIDER"):
        complete_json("test", MESSAGES, Answer)


def test_openai_provider_needs_a_url(openai, settings):
    settings.AI_BASE_URL = ""
    with pytest.raises(AIError, match="AI_BASE_URL"):
        complete_json("test", MESSAGES, Answer)


def test_stub_answers_offline():
    user = json.dumps({"brand": "Coach", "offer_text": "selected  items 30% off"})
    messages = [{"role": "system", "content": "x"}, {"role": "user", "content": user}]

    result = complete_json("standardize", messages, StandardizeOutput)

    assert (result.model, result.data.standardized_en) == ("stub", "Selected items 30% off")
    assert AICallLog.objects.get().model == "stub"
