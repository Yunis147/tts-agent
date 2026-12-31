from collections import deque
from collections.abc import Iterable

from server.models.schema_selection import SelectionRequest, TableSelection
from server.models.provider import TokenUsage
from server.llm.provider import ProviderError
from server.models.intent import IntentRequest, IntentResponse
from server.models.provider import ProviderFailure, ProviderResult


class MockProvider:
    def __init__(
        self,
        responses: Iterable[TableSelection | IntentResponse | ProviderResult | ProviderFailure] | None = None,
        *,
        model: str = "scripted-mock",
    ) -> None:
        self.model = model
        self._responses = deque(responses or ())

    def select_tables(self, request: SelectionRequest) -> tuple[TableSelection, TokenUsage]:
        response = self._next()
        if not isinstance(response, TableSelection):
            raise ProviderError(ProviderFailure(code="invalid_response", provider="mock", model=self.model))
        return response, TokenUsage()

    def _next(self):
        if not self._responses:
            raise ProviderError(
                ProviderFailure(code="mock_exhausted", provider="mock", model=self.model)
            )
        response = self._responses.popleft()
        if isinstance(response, ProviderFailure):
            raise ProviderError(response.model_copy(update={"provider": "mock", "model": self.model}))
        return response

    def generate_intent(self, request: IntentRequest) -> ProviderResult:
        response = self._next()
        if isinstance(response, TableSelection):
            raise ProviderError(ProviderFailure(code="invalid_response", provider="mock", model=self.model))
        if isinstance(response, IntentResponse):
            return ProviderResult(provider="mock", model=self.model, intent=response)
        return response.model_copy(update={"provider": "mock", "model": self.model})
