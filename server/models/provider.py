from typing import Annotated, Literal

from pydantic import Field

from server.models.intent import Contract, IntentResponse, NonBlank

ProviderName = Literal["mock", "gemini", "ollama", "groq"]
TokenCount = Annotated[int, Field(ge=0)]
ErrorCode = Literal[
    "authentication",
    "quota_exceeded",
    "timeout",
    "unavailable",
    "invalid_request",
    "model_not_found",
    "invalid_response",
    "blocked",
    "mock_exhausted",
]


class TokenUsage(Contract):
    input_tokens: TokenCount | None = None
    output_tokens: TokenCount | None = None
    total_tokens: TokenCount | None = None
    cached_input_tokens: TokenCount | None = None
    thinking_tokens: TokenCount | None = None


class ProviderResult(Contract):
    provider: ProviderName
    model: NonBlank
    intent: IntentResponse
    usage: TokenUsage = TokenUsage()


class ProviderFailure(Contract):
    code: ErrorCode
    provider: ProviderName
    model: NonBlank
    status_code: Annotated[int, Field(ge=100, le=599)] | None = None
    usage: TokenUsage = TokenUsage()
