import pytest

from server.config.settings import AppSettings, ReaderSettings
from server.core.query_pipeline import create_query_pipeline
from server.llm.factory import create_provider
from server.models.intent import IntentResponse, QueryPlan
from server.models.provider import ProviderResult


@pytest.mark.live_provider
def test_live_ollama_corrects_feature_and_mysql_returns_rows(pytestconfig):
    if pytestconfig.getoption("--live-provider") != "ollama":
        pytest.skip("This test uses local Ollama.")
    settings = AppSettings.from_env()
    assert settings.llm_provider == "ollama"
    ollama = create_provider(settings)

    class WithMissingGroupBy:
        def generate_intent(self, request):
            if request.previous_plan is not None:
                assert "GROUP BY" in request.correction_feedback
                return ollama.generate_intent(request)
            plan = QueryPlan.model_validate_json('''{
                "operation":"select", "entities":{"base":"customers"},
                "projections":["customers.city"], "metrics":[{"alias":"n","function":"count"}],
                "order_by":[{"field":"customers.city","direction":"asc"}]
            }''')
            return ProviderResult(provider="mock", model="fault-fixture", intent=IntentResponse(status="plan", plan=plan))

    pipeline = create_query_pipeline(settings, ReaderSettings.from_env(), provider=WithMissingGroupBy())
    result = pipeline.submit("For each city, count all customers in that city. Sort by city ascending.")
    assert result.status == "success", (result.code, result.message, result.events)
    assert result.model_calls == 2 and result.corrections == 1
    assert result.execution.rows == ((None, 1), ("Hyderabad", 2), ("Pune", 2))
    print(f"Ollama repaired the deliberately incomplete GROUP BY plan. MySQL rows: {result.execution.rows}")
