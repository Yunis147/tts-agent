from datetime import date
import json

import httpx
import pytest

from server.core.intent_session import IntentSession
from server.core.schema_context import SchemaCache
from server.llm.mock import MockProvider
from server.llm.ollama import OllamaProvider
from server.llm.provider import ProviderError
from server.models.intent import IntentResponse, QueryPlan
from server.models.provider import ProviderFailure, ProviderResult, TokenUsage
from server.models.schema import Column, Relationship, SchemaSnapshot, Table

_SCHEMA = SchemaSnapshot(
    (
        Table("customers", (Column("id", "int", False), Column("city", "varchar", True))),
        Table("orders", (Column("id", "int", False), Column("customer_id", "int", False), Column("total_amount", "decimal", False), Column("order_date", "date", False))),
    ),
    (Relationship("customer_orders", "orders", "customers", ("customer_id",), ("id",)),),
)


def planned(**kwargs):
    return IntentResponse(status="plan", plan=QueryPlan.model_validate_json(json.dumps(kwargs)))


_COUNT = planned(
    operation="select", entities={"base": "customers"},
    metrics=[{"alias": "customer_count", "function": "count"}],
)
_NOVEMBER = planned(
    operation="select", entities={"base": "orders"}, projections=["orders.id"],
    date_ranges=[{"field": "orders.order_date", "start_inclusive": "2026-11-01", "end_exclusive": "2026-12-01"}],
)


class RecordingProvider(MockProvider):
    def __init__(self, responses):
        super().__init__(responses)
        self.requests = []

    def generate_intent(self, request):
        self.requests.append(request)
        return super().generate_intent(request)


def session(provider, *, limit=3, cache=None):
    return IntentSession(
        provider, cache or SchemaCache(lambda: _SCHEMA),
        max_clarification_turns=limit, clock=lambda: date(2026, 12, 15),
    )


def test_clear_request_uses_one_call_with_full_schema_and_usage():
    usage = TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15)
    provider = RecordingProvider([ProviderResult(provider="mock", model="fixture", intent=_COUNT, usage=usage)])
    result = session(provider).submit("How many customers are there?")
    assert result.intent == _COUNT
    assert result.usage == usage
    assert len(provider.requests) == 1
    context = json.loads(provider.requests[0].schema_context)
    assert [table["name"] for table in context["schema"]["tables"]] == ["customers", "orders"]


def test_vague_date_clarification_precedes_provider_and_merges_reply():
    provider = RecordingProvider([_NOVEMBER])
    workflow = session(provider)
    assert workflow.submit("Show recent orders").intent.status == "clarification"
    assert not provider.requests
    assert workflow.submit("Last month").intent == _NOVEMBER
    request = provider.requests[0]
    assert request.question == "Show recent orders"
    assert request.clarifications[0].answer == "Last month"
    context = json.loads(request.schema_context)
    assert context["calendar"]["ranges_start_inclusive_end_exclusive"]["last month"] == ["2026-11-01", "2026-12-01"]


def test_unspecified_comparison_period_asks_for_dates_before_calling_provider():
    payment = Table("payment", (Column("amount", "decimal", False), Column("payment_date", "date", False)))
    fixture = SchemaSnapshot((*_SCHEMA.tables, payment), _SCHEMA.relationships)
    plan = planned(
        operation="select", entities={"base": "payment"},
        metrics=[{"alias": "total", "function": "sum", "field": "payment.amount"}],
        date_ranges=[{"field": "payment.payment_date", "start_inclusive": "2026-11-01", "end_exclusive": "2026-12-01"}],
    )
    provider = RecordingProvider([plan])
    workflow = session(provider, cache=SchemaCache(lambda: fixture))
    question = "What was the total in the payment table during the period I'm comparing?"
    reply = workflow.submit(question).intent
    assert reply.status == "clarification" and "date range" in reply.message
    assert not provider.requests
    assert workflow.submit("November 2026").intent == plan
    assert provider.requests[0].question == question
    assert provider.requests[0].clarifications[0].answer == "November 2026"


def test_pending_question_keeps_date_anchor_across_midnight():
    dates = iter([date(2026, 12, 31), date(2027, 1, 1)])
    workflow = IntentSession(RecordingProvider([_NOVEMBER]), SchemaCache(lambda: _SCHEMA), clock=lambda: next(dates))
    assert workflow.submit("Show recent orders").intent.status == "clarification"
    assert workflow.submit("Last month").intent == _NOVEMBER


def test_ambiguous_revenue_asks_for_business_definition():
    provider = RecordingProvider([])
    reply = session(provider).submit("What was revenue?").intent
    assert reply.status == "clarification"
    assert "gross" in reply.message and "net" in reply.message
    assert not provider.requests


def test_model_clarification_and_retry_state_are_bounded_and_isolated():
    needed = IntentResponse(status="clarification", message="Which city?")
    provider = RecordingProvider([needed, needed, _COUNT])
    first, second = session(provider, limit=1), session(provider)
    assert first.submit("How many customers are local?").intent == needed
    assert first.submit("Unclear").intent.status == "unsupported"
    assert second.submit("How many customers?").intent == _COUNT
    assert provider.requests[1].clarifications[0].answer == "Unclear"
    assert provider.requests[2].clarifications == ()


def test_no_clarification_budget_and_cancel():
    provider = RecordingProvider([_COUNT])
    assert session(provider, limit=0).submit("Recent orders").intent.status == "unsupported"
    workflow = session(provider)
    assert workflow.submit("Recent orders").intent.status == "clarification"
    workflow.cancel_pending()
    assert workflow.submit("How many customers?").intent == _COUNT
    assert provider.requests[0].clarifications == ()


def test_follow_up_preserves_one_prior_plan_and_keeps_required_schema():
    provider = RecordingProvider([_COUNT, _COUNT, _NOVEMBER])
    workflow = session(provider)
    with pytest.raises(ValueError, match="Start with"):
        workflow.submit("Only in Pune", follow_up=True)
    workflow.submit("How many customers?")
    workflow.submit("Only in Pune", follow_up=True)
    workflow.submit("Show orders last month")
    follow_up = provider.requests[1].follow_up
    assert follow_up is not None
    assert (follow_up.question, follow_up.plan) == ("How many customers?", _COUNT.plan)
    assert [table["name"] for table in json.loads(provider.requests[1].schema_context)["schema"]["tables"]] == ["customers", "orders"]
    assert provider.requests[2].follow_up is None


@pytest.mark.parametrize("candidate", [
    planned(operation="select", entities={"base": "customers"}, projections=["customers.secret"]),
    planned(operation="select", entities={"base": "customers", "related": ["orders"]}, projections=["orders.id"], joins=[{"type": "inner", "relationship": "invented"}]),
    planned(operation="select", entities={"base": "customers"}, projections=["customers.id"], date_ranges=[{"field": "customers.id", "start_inclusive": "2026-11-01", "end_exclusive": "2026-12-01"}]),
])
def test_out_of_scope_plan_is_never_returned(candidate):
    result = session(RecordingProvider([candidate])).submit("Find orders and customers")
    assert result.intent.status == "unsupported"
    assert result.intent.plan is None


def test_date_mismatch_does_not_return_a_resolved_plan():
    outcome = session(RecordingProvider([_NOVEMBER])).submit("Show orders last week").intent
    assert outcome.status == "unsupported"
    assert "date range" in outcome.message


def test_provider_failure_keeps_clarification_pending_for_retry():
    provider = RecordingProvider([ProviderFailure(code="timeout", provider="mock", model="fixture"), _NOVEMBER])
    workflow = session(provider)
    workflow.submit("Show recent orders")
    with pytest.raises(ProviderError, match="timeout"):
        workflow.submit("Last week")
    assert workflow.submit("Last month").intent == _NOVEMBER
    assert len(provider.requests[-1].clarifications) == 1


def test_bad_provider_json_is_rejected_in_session():
    provider = OllamaProvider(
        model="mock", base_url="http://localhost:11434", timeout_seconds=5,
        transport=httpx.MockTransport(lambda request: httpx.Response(
            200, json={"done": True, "message": {"content": "not valid JSON"}}
        )),
    )
    with pytest.raises(ProviderError, match="invalid_response"):
        session(provider).submit("How many customers?")
