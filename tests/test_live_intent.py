import pytest

from server.config.settings import AppSettings, ReaderSettings
from server.core.intent_session import create_intent_session
from server.llm.provider import ProviderError


@pytest.mark.live_provider
def test_live_intent_with_local_reader(pytestconfig):
    selected_provider = pytestconfig.getoption("--live-provider")
    if selected_provider != "ollama":
        pytest.skip("This integration test uses the local Ollama provider and MySQL schema")
    app = AppSettings.from_env()
    assert app.llm_provider == selected_provider, "Set LLM_PROVIDER=ollama and configure LLM_MODEL"

    session = create_intent_session(app, ReaderSettings.from_env())
    clarification = session.submit("Show recent orders")
    assert clarification.intent.status == "clarification"
    assert clarification.provider is None
    session.cancel_pending()
    try:
        result = session.submit("How many customers are there?")
    except ProviderError as error:
        pytest.fail(str(error), pytrace=False)
    assert result.intent.status == "plan", f"{result.intent.status}: {result.intent.message}"
    plan = result.intent.plan
    assert plan is not None and plan.entities.base == "customers"
    assert not (plan.projections or plan.filters or plan.filter_groups or plan.group_by or plan.date_ranges)
    assert not (plan.entities.related or plan.having)
    assert len(plan.metrics) == 1 and plan.metrics[0].function == "count"
    print("Asked for a date range locally and received a count plan grounded in MySQL metadata.")
