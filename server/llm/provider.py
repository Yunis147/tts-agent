from typing import Protocol, TypeVar

from pydantic import ValidationError

from server.models.intent import Contract, IntentRequest
from server.models.provider import ErrorCode, ProviderFailure, ProviderName, ProviderResult, TokenUsage
from server.models.review import ReviewRequest, ReviewResult

from server.models.schema_selection import SelectionRequest, TableSelection

Response = TypeVar("Response", bound=Contract)


class IntentProvider(Protocol):
    def select_tables(self, request: SelectionRequest) -> tuple[TableSelection, TokenUsage]:
        ...

    def generate_intent(self, request: IntentRequest) -> ProviderResult:
        """Generate an intent or correct the previous plan using sanitized feedback."""
        ...


class SQLReviewer(Protocol):
    def review_query(self, request: ReviewRequest) -> ReviewResult:
        """Assess semantics of an already code-validated SQL payload."""
        ...


class ProviderError(RuntimeError):
    def __init__(self, failure: ProviderFailure) -> None:
        self.failure = failure
        super().__init__(f"{failure.provider} provider failed ({failure.code})")


def error_for_status(status: int) -> ErrorCode:
    if status in {401, 403}:
        return "authentication"
    if status in {408, 504}:
        return "timeout"
    if status == 429:
        return "quota_exceeded"
    if status == 404:
        return "model_not_found"
    if status >= 500:
        return "unavailable"
    return "invalid_request"


def parse_response(
    content: object, response_type: type[Response], *, provider: ProviderName, model: str, usage: TokenUsage
) -> Response:
    if isinstance(content, str):
        try:
            return response_type.model_validate_json(content)
        except ValidationError:
            pass
    # Keep the response body and validation input out of the failure and traceback.
    raise ProviderError(
        ProviderFailure(code="invalid_response", provider=provider, model=model, usage=usage)
    )


def token_count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None
