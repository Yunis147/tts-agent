import pytest

from server.config.settings import AppSettings
from server.llm.factory import create_provider
from server.llm.provider import ProviderError
from server.models.intent import IntentRequest


@pytest.mark.live_provider
def test_live_provider_returns_a_customer_count_plan(pytestconfig):
    selected_provider = pytestconfig.getoption("--live-provider")
    settings = AppSettings.from_env()
    if settings.llm_provider != selected_provider:
        pytest.fail(f"Set LLM_PROVIDER={selected_provider} and configure LLM_MODEL first")

    request = IntentRequest(
        question="How many customers are there?",
        schema_context="Synthetic schema: customers(id INTEGER PRIMARY KEY, name VARCHAR).",
    )
    try:
        response = create_provider(settings).generate_intent(request)
    except ProviderError as error:
        pytest.fail(str(error), pytrace=False)

    assert response.intent.status == "plan", (
        f"{response.provider} ({response.model}) returned {response.intent.status!r}. "
        f"Model reason: {response.intent.message!r}"
    )
    plan = response.intent.plan
    assert plan is not None
    assert plan.entities.base == "customers"
    assert not (plan.filters or plan.filter_groups or plan.date_ranges or plan.having)
    assert not (plan.entities.related or plan.projections or plan.group_by)
    assert len(plan.metrics) == 1
    assert plan.metrics[0].function == "count"
    print(f"{response.provider} returned a valid customer count plan ({response.model}).")
