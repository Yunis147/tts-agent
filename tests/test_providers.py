import json

import httpx
import pytest
from google import genai
from pydantic import SecretStr

from server.config.settings import AppSettings
from server.llm.factory import create_provider
from server.llm.gemini import GeminiProvider
from server.llm.groq import GroqProvider
from server.llm.ollama import OllamaProvider
from server.llm.provider import ProviderError
from server.models.intent import IntentRequest, IntentResponse, QueryPlan
from server.models.provider import ProviderFailure, ProviderResult, TokenUsage
from server.models.review import ReviewAdvice, ReviewRequest

REQUEST = IntentRequest(question="How many customers are there?", schema_context="customers(id)")
PLAN = QueryPlan.model_validate_json('''{
  "operation":"select","entities":{"base":"customers"},
  "metrics":[{"alias":"customers_count","function":"count"}]
}''')
INTENT = IntentResponse(status="plan", plan=PLAN)


def test_factory_switches_via_environment_without_contacting_providers(tmp_path, monkeypatch):
    for name in AppSettings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    env = tmp_path / ".env"
    for name, kind, extra in [
        ("ollama", OllamaProvider, "OLLAMA_THINK=false\n"),
        ("gemini", GeminiProvider, "GEMINI_API_KEY=fake-for-testing\n"),
        ("groq", GroqProvider, "GROQ_API_KEY=fake-for-testing\n"),
    ]:
        env.write_text(f"LLM_PROVIDER={name}\nLLM_MODEL=example\nLLM_TIMEOUT_SECONDS=9\n{extra}", encoding="utf-8")
        provider = create_provider(AppSettings.from_env(env))
        assert isinstance(provider, kind)
        assert (provider.model, provider.timeout_seconds) == ("example", 9)
        if isinstance(provider, OllamaProvider):
            assert provider.think is False


def test_groq_sends_structured_intent_request_and_reports_usage():
    def handle(request):
        payload = json.loads(request.content)
        assert str(request.url) == "https://api.groq.com/openai/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer fixture-key"
        assert payload["model"] == "openai/gpt-oss-120b"
        assert payload["response_format"]["json_schema"]["schema"] == IntentResponse.model_json_schema()
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": INTENT.model_dump_json()}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
        })

    provider = GroqProvider(
        model="openai/gpt-oss-120b", api_key=SecretStr("fixture-key"),
        timeout_seconds=5, transport=httpx.MockTransport(handle),
    )
    result = provider.generate_intent(REQUEST)
    assert (result.provider, result.intent, result.usage.total_tokens) == ("groq", INTENT, 20)


def test_mock_scripts_success_failure_usage_and_exhaustion():
    scripted_usage = TokenUsage(input_tokens=12, output_tokens=8, total_tokens=20)
    mock = create_provider(AppSettings(), mock_responses=[
        ProviderResult(provider="mock", model="fixture", intent=INTENT, usage=scripted_usage),
        ProviderFailure(code="quota_exceeded", provider="mock", model="fixture"),
        IntentResponse(status="clarification", message="Which date range?"),
    ])
    assert mock.generate_intent(REQUEST).usage == scripted_usage
    with pytest.raises(ProviderError) as error:
        mock.generate_intent(REQUEST)
    assert error.value.failure.code == "quota_exceeded"
    assert mock.generate_intent(REQUEST).intent.status == "clarification"
    with pytest.raises(ProviderError) as error:
        mock.generate_intent(REQUEST)
    assert error.value.failure.code == "mock_exhausted"


def ollama_with_transport(handler, *, think=None):
    return OllamaProvider(
        model="mock-ollama", base_url="http://localhost:11434", timeout_seconds=3,
        think=think, transport=httpx.MockTransport(handler),
    )


@pytest.mark.parametrize("think", [None, False, True])
def test_ollama_sends_schema_correction_and_thinking_option(think):
    def handler(request):
        assert request.method == "POST"
        assert request.url.path == "/api/chat"
        assert request.extensions["timeout"]["read"] == 3
        payload = json.loads(request.content)
        assert payload["format"] == IntentResponse.model_json_schema()
        assert payload["stream"] is False
        assert payload["options"]["temperature"] == 0
        assert payload["model"] == "mock-ollama"
        assert ("think" in payload) == (think is not None)
        assert payload.get("think") is think
        example = payload["messages"][0]["content"].split("Example response:\n", 1)[1].splitlines()[0]
        example_plan = IntentResponse.model_validate_json(example).plan
        assert example_plan is not None
        assert example_plan.entities.base == "books"
        assert example_plan.metrics[0].function == "count"
        assert example_plan.metrics[0].field is None
        content = json.loads(payload["messages"][1]["content"])
        assert content["previous_plan"]["operation"] == "select"
        assert content["correction_feedback"] == "Use a row count."
        assert "edit only the fields" in payload["messages"][0]["content"]
        return httpx.Response(200, json={
            "done": True, "done_reason": "stop", "message": {"content": INTENT.model_dump_json()},
            "prompt_eval_count": 12, "eval_count": 8, "prompt_eval_cached_count": 4,
        })

    request = IntentRequest(
        question=REQUEST.question, schema_context=REQUEST.schema_context,
        previous_plan=PLAN, correction_feedback="Use a row count.",
    )
    result = ollama_with_transport(handler, think=think).generate_intent(request)
    assert result.intent == INTENT
    assert result.usage == TokenUsage(input_tokens=12, output_tokens=8, total_tokens=20, cached_input_tokens=4)


@pytest.mark.parametrize(("status", "code"), [
    (400, "invalid_request"), (401, "authentication"), (403, "authentication"),
    (404, "model_not_found"), (408, "timeout"), (429, "quota_exceeded"),
    (503, "unavailable"), (504, "timeout"),
])
def test_ollama_normalizes_http_failures_without_exposing_the_response(status, code):
    adapter = ollama_with_transport(lambda request: httpx.Response(status, json={"error": "private response"}))
    with pytest.raises(ProviderError) as error:
        adapter.generate_intent(REQUEST)
    assert (error.value.failure.code, error.value.failure.status_code) == (code, status)
    assert "private response" not in str(error.value)


@pytest.mark.parametrize(("exception", "code"), [
    (httpx.ReadTimeout, "timeout"), (httpx.ConnectError, "unavailable"),
])
def test_ollama_normalizes_transport_failures(exception, code):
    def handler(request):
        raise exception("private transport error", request=request)

    with pytest.raises(ProviderError) as error:
        ollama_with_transport(handler).generate_intent(REQUEST)
    assert error.value.failure.code == code


@pytest.mark.parametrize("payload", [
    {"done": False, "message": {"content": INTENT.model_dump_json()}},
    {"done": True, "done_reason": "length"},
    {"done": True, "message": {"content": "private invalid answer"}},
    {"done": True, "message": {"content": '{"status":"plan","plan":{"operation":"delete"}}'}},
])
def test_ollama_rejects_invalid_output_and_preserves_known_usage(payload):
    adapter = ollama_with_transport(lambda request: httpx.Response(200, json={**payload, "eval_count": 4}))
    with pytest.raises(ProviderError) as error:
        adapter.generate_intent(REQUEST)
    assert error.value.failure.code == "invalid_response"
    assert error.value.failure.usage.output_tokens == 4
    assert "private invalid answer" not in str(error.value)


def gemini_with_transport(monkeypatch, handler):
    client_class = genai.Client
    monkeypatch.delenv("GOOGLE_GEMINI_BASE_URL", raising=False)

    def mock_client(**kwargs):
        options = kwargs["http_options"]
        assert options.timeout == 4000
        assert options.retry_options.attempts == 1
        transport = httpx.MockTransport(handler)
        options.httpx_client = httpx.Client(transport=transport, trust_env=False)
        options.async_client_args = {"transport": transport, "trust_env": False}
        return client_class(**kwargs)

    monkeypatch.setattr(genai, "Client", mock_client)
    return GeminiProvider(model="mock-gemini", api_key=SecretStr("fake-for-testing"), timeout_seconds=4)


def test_gemini_sdk_serializes_schema_and_reads_usage_without_network(monkeypatch):
    def handler(request):
        assert request.url.path.endswith("/models/mock-gemini:generateContent")
        assert request.headers["x-goog-api-key"] == "fake-for-testing"
        payload = json.loads(request.content)
        assert payload["generationConfig"]["responseMimeType"] == "application/json"
        assert payload["generationConfig"]["responseJsonSchema"]["properties"]["status"]["enum"] == [
            "plan", "clarification", "unsupported", "schema_required"
        ]
        return httpx.Response(200, json={
            "candidates": [{
                "content": {"role": "model", "parts": [{"text": INTENT.model_dump_json()}]},
                "finishReason": "STOP",
            }],
            "usageMetadata": {
                "promptTokenCount": 10, "candidatesTokenCount": 5, "thoughtsTokenCount": 2,
                "cachedContentTokenCount": 3, "totalTokenCount": 17,
            },
        })

    result = gemini_with_transport(monkeypatch, handler).generate_intent(REQUEST)
    assert result.intent == INTENT
    assert result.usage == TokenUsage(
        input_tokens=10, output_tokens=5, total_tokens=17, cached_input_tokens=3, thinking_tokens=2
    )


def test_gemini_sdk_quota_failure_is_sanitized_and_does_not_retry(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(429, json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "private quota error"}})

    adapter = gemini_with_transport(monkeypatch, handler)
    with pytest.raises(ProviderError) as error:
        adapter.generate_intent(REQUEST)
    assert (error.value.failure.code, error.value.failure.status_code) == ("quota_exceeded", 429)
    assert len(calls) == 1
    assert "private quota error" not in str(error.value)


def test_gemini_sdk_timeout_is_normalized(monkeypatch):
    def handler(request):
        raise httpx.ReadTimeout("private timeout error", request=request)

    with pytest.raises(ProviderError) as error:
        gemini_with_transport(monkeypatch, handler).generate_intent(REQUEST)
    assert error.value.failure.code == "timeout"


@pytest.mark.parametrize(("payload", "code"), [
    ({"promptFeedback": {"blockReason": "SAFETY"}}, "blocked"),
    ({"candidates": [{"finishReason": "MAX_TOKENS"}]}, "invalid_response"),
    ({"candidates": [{"content": {"parts": [{"text": "private invalid answer"}]}}]}, "invalid_response"),
])
def test_gemini_rejects_blocked_or_invalid_output(monkeypatch, payload, code):
    adapter = gemini_with_transport(monkeypatch, lambda request: httpx.Response(200, json=payload))
    with pytest.raises(ProviderError) as error:
        adapter.generate_intent(REQUEST)
    assert error.value.failure.code == code


def test_ollama_review_uses_its_own_response_schema_and_usage():
    def handler(request):
        payload = json.loads(request.content)
        assert payload["format"] == ReviewAdvice.model_json_schema()
        assert json.loads(payload["messages"][1]["content"])["bound_values_json"] == "[100]"
        return httpx.Response(200, json={
            "done": True, "message": {"content": '{"verdict":"correct","reason":"Matches the plan."}'},
            "eval_count": 5,
        })

    result = ollama_with_transport(handler).review_query(ReviewRequest(
        question=REQUEST.question, plan=PLAN, sql="SELECT count(*) FROM `customers` LIMIT ?", bound_values_json="[100]",
    ))
    assert result.advice.verdict == "correct" and result.usage.output_tokens == 5


def test_gemini_review_uses_its_own_response_schema_without_network(monkeypatch):
    def handler(request):
        payload = json.loads(request.content)
        assert payload["generationConfig"]["responseJsonSchema"]["properties"]["verdict"]["enum"] == [
            "correct", "incorrect", "uncertain",
        ]
        return httpx.Response(200, json={"candidates": [{
            "content": {"parts": [{"text": '{"verdict":"uncertain","reason":"Scope unclear."}'}]},
            "finishReason": "STOP",
        }]})

    result = gemini_with_transport(monkeypatch, handler).review_query(ReviewRequest(
        question=REQUEST.question, plan=PLAN, sql="SELECT count(*) FROM `customers` LIMIT ?", bound_values_json="[100]",
    ))
    assert result.advice.verdict == "uncertain"


@pytest.mark.parametrize("kind", ["gemini", "groq", "ollama"])
def test_selector_transport(kind, monkeypatch):
    from server.models.schema_selection import SelectionRequest, TableSelection
    selection = TableSelection.model_validate_json('{"selected_tables":[{"name":"customers","columns":["id"]}]}')
    request = SelectionRequest(question="Count customers", clarifications=(), previous_plan=None,
                               required=(), catalog={"tables": []}, business_terms=[])
    def handler(http_request):
        payload = json.loads(http_request.content)
        assert "selected_tables" in json.dumps(payload)
        text = selection.model_dump_json()
        if kind == "gemini":
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}]})
        if kind == "groq":
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": text}}]})
        return httpx.Response(200, json={"done": True, "message": {"content": text}})
    transport = httpx.MockTransport(handler)
    if kind == "gemini":
        provider = gemini_with_transport(monkeypatch, handler)
    elif kind == "groq":
        provider = GroqProvider(model="test", api_key=SecretStr("test"), timeout_seconds=5, transport=transport)
    else:
        provider = OllamaProvider(model="test", base_url="http://localhost", timeout_seconds=5, transport=transport)
    assert provider.select_tables(request)[0] == selection
