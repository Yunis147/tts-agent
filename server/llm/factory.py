from collections.abc import Iterable

from server.config.settings import AppSettings
from server.llm.mock import MockProvider
from server.llm.provider import IntentProvider
from server.models.schema_selection import TableSelection
from server.models.intent import IntentResponse
from server.models.provider import ProviderFailure, ProviderResult


def create_provider(
    settings: AppSettings,
    *,
    mock_responses: Iterable[TableSelection | IntentResponse | ProviderResult | ProviderFailure] | None = None,
) -> IntentProvider:
    if settings.llm_provider == "mock":
        return MockProvider(mock_responses, model=settings.llm_model or "scripted-mock")
    if mock_responses is not None:
        raise ValueError("Scripted responses require LLM_PROVIDER=mock")
    if settings.llm_model is None:
        raise ValueError("LLM_MODEL is required for a live provider")

    if settings.llm_provider == "ollama":
        from server.llm.ollama import OllamaProvider

        return OllamaProvider(
            model=settings.llm_model,
            base_url=str(settings.ollama_base_url),
            timeout_seconds=settings.llm_timeout_seconds,
            think=settings.ollama_think,
        )

    if settings.llm_provider == "groq":
        from server.llm.groq import GroqProvider

        if settings.groq_api_key is None:
            raise ValueError("GROQ_API_KEY is required for Groq")
        return GroqProvider(
            model=settings.llm_model,
            api_key=settings.groq_api_key,
            timeout_seconds=settings.llm_timeout_seconds,
        )

    from server.llm.gemini import GeminiProvider

    if settings.gemini_api_key is None:
        raise ValueError("GEMINI_API_KEY is required for Gemini")
    return GeminiProvider(
        model=settings.llm_model,
        api_key=settings.gemini_api_key,
        timeout_seconds=settings.llm_timeout_seconds,
    )
