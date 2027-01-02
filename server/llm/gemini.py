from server.llm.selection import SelectionRequest, TableSelection, SELECTION_PROMPT
import httpx
from google import genai
from google.genai import errors, types
from pydantic import SecretStr

from server.llm.prompts import REVIEW_PROMPT, intent_prompt, request_json
from server.llm.provider import ProviderError, Response, error_for_status, parse_response, token_count
from server.models.intent import Contract, IntentRequest, IntentResponse
from server.models.provider import ErrorCode, ProviderFailure, ProviderResult, TokenUsage
from server.models.review import ReviewAdvice, ReviewRequest, ReviewResult


class GeminiProvider:
    def __init__(self, *, model: str, api_key: SecretStr, timeout_seconds: int) -> None:
        self.model = model
        self._api_key = api_key
        self.timeout_seconds = timeout_seconds

    def select_tables(self, request: SelectionRequest) -> tuple[TableSelection, TokenUsage]:
        return self._generate(request, TableSelection, SELECTION_PROMPT)

    def generate_intent(self, request: IntentRequest) -> ProviderResult:
        intent, usage = self._generate(request, IntentResponse, intent_prompt(request))
        return ProviderResult(provider="gemini", model=self.model, intent=intent, usage=usage)

    def review_query(self, request: ReviewRequest) -> ReviewResult:
        advice, usage = self._generate(request, ReviewAdvice, REVIEW_PROMPT)
        return ReviewResult(advice=advice, usage=usage)

    def _generate(
        self, request: Contract, response_type: type[Response], prompt: str
    ) -> tuple[Response, TokenUsage]:
        options = types.HttpOptions(
            timeout=self.timeout_seconds * 1000,
            retry_options=types.HttpRetryOptions(attempts=1),
        )
        config = types.GenerateContentConfig(
            system_instruction=prompt,
            response_mime_type="application/json",
            response_json_schema=response_type.model_json_schema(),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        try:
            with genai.Client(
                api_key=self._api_key.get_secret_value(), vertexai=False, http_options=options
            ) as client:
                response = client.models.generate_content(
                    model=self.model, contents=request_json(request), config=config
                )
        except errors.APIError as exc:
            code = error_for_status(exc.code)
            if exc.status == "RESOURCE_EXHAUSTED":
                code = "quota_exceeded"
            raise self._failure(code, status_code=exc.code, detail=f"HTTP {exc.code}") from None
        except httpx.TimeoutException as exc:
            raise self._failure("timeout", detail=type(exc).__name__) from None
        except httpx.RequestError as exc:
            raise self._failure("unavailable", detail=type(exc).__name__) from None
        except ValueError:
            raise self._failure("invalid_response", detail="Could not decode the Gemini API response") from None

        metadata = response.usage_metadata
        usage = TokenUsage(
            input_tokens=token_count(metadata.prompt_token_count) if metadata else None,
            output_tokens=token_count(metadata.candidates_token_count) if metadata else None,
            total_tokens=token_count(metadata.total_token_count) if metadata else None,
            cached_input_tokens=token_count(metadata.cached_content_token_count) if metadata else None,
            thinking_tokens=token_count(metadata.thoughts_token_count) if metadata else None,
        )
        feedback = response.prompt_feedback
        if feedback and feedback.block_reason not in (None, "BLOCKED_REASON_UNSPECIFIED"):
            raise self._failure("blocked", usage=usage)
        if response.candidates:
            finish = response.candidates[0].finish_reason
            if finish in {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "RECITATION"}:
                raise self._failure("blocked", usage=usage)
            if finish not in (None, "STOP", "FINISH_REASON_UNSPECIFIED"):
                raise self._failure("invalid_response", usage=usage, detail=f"Finish reason: {finish}")
        return parse_response(response.text, response_type, provider="gemini", model=self.model, usage=usage), usage

    def _failure(
        self, code: ErrorCode, *, status_code: int | None = None, usage: TokenUsage = TokenUsage(),
        detail: str | None = None,
    ) -> ProviderError:
        return ProviderError(
            ProviderFailure(
                code=code, provider="gemini", model=self.model, status_code=status_code, usage=usage
            ), detail=detail,
        )
