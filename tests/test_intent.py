import json
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from server.models.intent import IntentRequest, IntentResponse, QueryPlan

BASE_PLAN = {
    "operation": "select",
    "entities": {"base": "customers"},
    "projections": ["customers.id"],
}


def test_architecture_example_is_a_valid_query_plan():
    architecture = Path(__file__).resolve().parents[1] / "docs" / "architecture.md"
    example = architecture.read_text(encoding="utf-8").split("```json", 1)[1].split("```", 1)[0]
    plan = QueryPlan.model_validate_json(example)
    assert plan.joins[0].relationship == "customer_orders"
    assert plan.having[0].metric == plan.metrics[0].alias == "total_spending"
    assert plan.date_ranges[0].end_exclusive == date(2026, 12, 1)
    assert plan.limit == 10


def test_supports_count_distinct_or_groups_and_literal_values():
    plan = QueryPlan.model_validate_json(json.dumps({
        **BASE_PLAN,
        "projections": [],
        "metrics": [{"function": "count", "alias": "cities", "field": "customers.city", "distinct": True}],
        "filter_groups": [
            [{"field": "customers.city", "op": "is_null"}],
            [{"field": "customers.city", "op": "in", "value": ["Hyderabad", "Pune"]}],
        ],
        "filters": [{"field": "customers.name", "op": "eq", "value": "O'Connor"}],
    }))
    assert plan.metrics[0].distinct
    assert plan.filter_groups[1][0].value == ("Hyderabad", "Pune")
    assert plan.filters[0].value == "O'Connor"


@pytest.mark.parametrize("changes", [
    {"operation": "delete"},
    {"operation": "update"},
    {"sql": "SELECT 1"},
    {"projections": []},
    {"projections": ["*"]},
    {"projections": ["orders.id"]},
    {"joins": [{"type": "inner", "relationship": "customer_orders"}]},
    {"metrics": [{"function": "sum", "alias": "spend"}]},
    {"metrics": [{"function": "count", "alias": "id", "distinct": True}]},
    {"having": [{"metric": "unknown", "op": "gt", "value": 1}]},
    {"order_by": [{"metric": "unknown", "direction": "sideways"}]},
    {"order_by": [{"field": "customers.id", "metric": "spending", "direction": "asc"}]},
    {"limit": 0},
    {"limit": "10"},
    {"limit": True},
    {"filter_groups": [[]]},
    {"filters": [{"field": "customers.id", "op": "eq", "value": None}]},
    {"filters": [{"field": "customers.id", "op": "in", "value": []}]},
    {"filters": [{"field": "customers.id", "op": "like", "value": 42}]},
    {"date_ranges": [{
        "field": "customers.id", "start_inclusive": "2026-12-01", "end_exclusive": "2026-11-01"
    }]},
])
def test_invalid_plans_are_rejected(changes):
    with pytest.raises(ValidationError):
        QueryPlan.model_validate_json(json.dumps({**BASE_PLAN, **changes}))


def test_intent_result_has_exactly_one_outcome():
    plan = QueryPlan.model_validate_json(json.dumps(BASE_PLAN))
    assert IntentResponse(status="plan", plan=plan).message is None
    assert IntentResponse(status="clarification", message="Which date range?").plan is None
    assert IntentResponse(status="unsupported", message="Use a read-only request.").plan is None
    with pytest.raises(ValidationError):
        IntentResponse(status="clarification", plan=plan, message="Which date range?")
    with pytest.raises(ValidationError):
        IntentResponse(status="plan")
    with pytest.raises(ValidationError):
        IntentResponse(status="unsupported", message=" ")


def test_correction_requires_the_prior_plan_and_feedback():
    with pytest.raises(ValidationError):
        IntentRequest(question="List customers", schema_context="customers(id)", correction_feedback="Adjust")
