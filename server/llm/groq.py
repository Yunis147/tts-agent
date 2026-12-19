import httpx
from pydantic import SecretStr

from server.llm.prompts import intent_prompt, request_json
from server.llm.provider import ProviderError, error_for_status, parse_response, token_count
from server.models.intent import IntentRequest, IntentResponse
from server.models.provider import ErrorCode, ProviderFailure, ProviderResult, TokenUsage


class GroqProvider:
    def __init__(
        self, *, model: str, api_key: SecretStr, timeout_seconds: int,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.model = model
        self._api_key = api_key
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    def generate_intent(self, request: IntentRequest) -> ProviderResult:
        payload = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": intent_prompt(request)},
                {"role": "user", "content": request_json(request)},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "query_intent", "strict": False,
                    "schema": IntentResponse.model_json_schema(),
                },
            },
        }
        try:
            with httpx.Client(timeout=self.timeout_seconds, transport=self._transport) as client:
                response = client.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {self._api_key.get_secret_value()}"},
                    json=payload,
                )
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            raise self._failure(error_for_status(status), status_code=status) from None
        except httpx.TimeoutException:
            raise self._failure("timeout") from None
        except (httpx.RequestError, ImportError):
            raise self._failure("unavailable") from None
        except ValueError:
            raise self._failure("invalid_response") from None

        if not isinstance(data, dict):
            raise self._failure("invalid_response")
        counts = data.get("usage")
        counts = counts if isinstance(counts, dict) else {}
        usage = TokenUsage(
            input_tokens=token_count(counts.get("prompt_tokens")),
            output_tokens=token_count(counts.get("completion_tokens")),
            total_tokens=token_count(counts.get("total_tokens")),
        )
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise self._failure("invalid_response", usage=usage)
        choice = choices[0]
        if choice.get("finish_reason") != "stop":
            raise self._failure("invalid_response", usage=usage)
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        intent = parse_response(content, IntentResponse, provider="groq", model=self.model, usage=usage)
        return ProviderResult(provider="groq", model=self.model, intent=intent, usage=usage)

    def _failure(
        self, code: ErrorCode, *, status_code: int | None = None, usage: TokenUsage = TokenUsage(),
    ) -> ProviderError:
        return ProviderError(ProviderFailure(
            code=code, provider="groq", model=self.model, status_code=status_code, usage=usage,
        ))
