from server.llm.selection import SelectionRequest, TableSelection, SELECTION_PROMPT
import httpx

from server.llm.prompts import REVIEW_PROMPT, intent_prompt, request_json
from server.llm.provider import ProviderError, Response, error_for_status, parse_response, token_count
from server.models.intent import Contract, IntentRequest, IntentResponse
from server.models.provider import ErrorCode, ProviderFailure, ProviderResult, TokenUsage
from server.models.review import ReviewAdvice, ReviewRequest, ReviewResult


class OllamaProvider:
    def __init__(
        self,
        *,
        model: str,
        base_url: str,
        timeout_seconds: int,
        think: bool | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.model = model
        self.base_url = base_url
        self.timeout_seconds = timeout_seconds
        self.think = think
        self._transport = transport

    def select_tables(self, request: SelectionRequest) -> tuple[TableSelection, TokenUsage]:
        return self._generate(request, TableSelection, SELECTION_PROMPT)

    def generate_intent(self, request: IntentRequest) -> ProviderResult:
        intent, usage = self._generate(request, IntentResponse, intent_prompt(request))
        return ProviderResult(provider="ollama", model=self.model, intent=intent, usage=usage)

    def review_query(self, request: ReviewRequest) -> ReviewResult:
        advice, usage = self._generate(request, ReviewAdvice, REVIEW_PROMPT)
        return ReviewResult(advice=advice, usage=usage)

    def _generate(
        self, request: Contract, response_type: type[Response], prompt: str
    ) -> tuple[Response, TokenUsage]:
        payload = {
            "model": self.model,
            "format": response_type.model_json_schema(),
            "stream": False,
            "options": {"temperature": 0},
            "messages": [
                {"role": "system", "content": prompt},
                {"role": "user", "content": request_json(request)},
            ],
        }
        if self.think is not None:
            payload["think"] = self.think

        try:
            with httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout_seconds,
                transport=self._transport,
                trust_env=False,
            ) as client:
                response = client.post("/api/chat", json=payload)
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            raise self._failure(error_for_status(status), status_code=status) from None
        except httpx.TimeoutException:
            raise self._failure("timeout") from None
        except httpx.RequestError:
            raise self._failure("unavailable") from None
        except ValueError:
            raise self._failure("invalid_response") from None

        if not isinstance(data, dict):
            raise self._failure("invalid_response")
        input_tokens = token_count(data.get("prompt_eval_count"))
        output_tokens = token_count(data.get("eval_count"))
        usage = TokenUsage(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=(
                input_tokens + output_tokens
                if input_tokens is not None and output_tokens is not None
                else None
            ),
            cached_input_tokens=token_count(data.get("prompt_eval_cached_count")),
        )
        message = data.get("message")
        if data.get("done") is not True or data.get("done_reason") == "length" or "error" in data:
            raise self._failure("invalid_response", usage=usage)
        content = message.get("content") if isinstance(message, dict) else None
        return parse_response(content, response_type, provider="ollama", model=self.model, usage=usage), usage

    def _failure(
        self, code: ErrorCode, *, status_code: int | None = None, usage: TokenUsage = TokenUsage()
    ) -> ProviderError:
        return ProviderError(
            ProviderFailure(
                code=code, provider="ollama", model=self.model, status_code=status_code, usage=usage
            )
        )
