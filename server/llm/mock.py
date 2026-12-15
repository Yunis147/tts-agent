from collections import deque
from collections.abc import Iterable

from server.llm.provider import ProviderError
from server.models.intent import IntentRequest, IntentResponse
from server.models.provider import ProviderFailure, ProviderResult


class MockProvider:
    def __init__(
        self,
        responses: Iterable[IntentResponse | ProviderResult | ProviderFailure] | None = None,
        *,
        model: str = "scripted-mock",
    ) -> None:
        self.model = model
        self._responses = deque(responses or ())

    def generate_intent(self, request: IntentRequest) -> ProviderResult:
        if not self._responses:
            raise ProviderError(
                ProviderFailure(code="mock_exhausted", provider="mock", model=self.model)
            )
        response = self._responses.popleft()
        if isinstance(response, ProviderFailure):
            raise ProviderError(response.model_copy(update={"provider": "mock", "model": self.model}))
        if isinstance(response, IntentResponse):
            return ProviderResult(provider="mock", model=self.model, intent=response)
        return response.model_copy(update={"provider": "mock", "model": self.model})
