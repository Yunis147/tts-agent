from dataclasses import replace
import json

import pytest

from server.core.query_builder import CompiledQuery, compile_query
from server.core.query_validation import validate_query
from server.llm.provider import ProviderError
from server.models.intent import QueryPlan
from server.models.provider import ProviderFailure, TokenUsage
from server.models.review import ReviewAdvice, ReviewResult
from server.models.schema import Column, Relationship, SchemaSnapshot, Table


SCHEMA = SchemaSnapshot((
    Table("customers", (Column("id", "int", False), Column("name", "varchar", False), Column("city", "varchar", True))),
    Table("orders", (
        Column("id", "int", False), Column("customer_id", "int", False),
        Column("total_amount", "decimal", False), Column("order_date", "date", False),
    )),
), (Relationship("customer_orders", "orders", "customers", ("customer_id",), ("id",)),))


def plan(**changes):
    return QueryPlan.model_validate_json(json.dumps({
        "operation": "select", "entities": {"base": "customers"}, "projections": ["customers.id"],
        **changes,
    }))


def spending_plan(**changes):
    return plan(**({
        "entities": {"base": "customers", "related": ["orders"]},
        "joins": [{"type": "inner", "relationship": "customer_orders"}],
        "group_by": ["customers.id"],
        "metrics": [{"alias": "spending", "function": "sum", "field": "orders.total_amount"}],
        "having": [{"metric": "spending", "op": "gt", "value": 5000}],
        "date_ranges": [{"field": "orders.order_date", "start_inclusive": "2026-11-01", "end_exclusive": "2026-12-01"}],
        "order_by": [{"metric": "spending", "direction": "desc"}],
        "limit": 10,
    } | changes))


@pytest.mark.parametrize("resolved", [
    pytest.param(plan(), id="projection"),
    pytest.param(plan(projections=["customers.name"], distinct=True), id="distinct-projection"),
    pytest.param(plan(projections=[], metrics=[{"alias": "n", "function": "count"}]), id="count"),
    pytest.param(plan(projections=[], metrics=[{"alias": "n", "function": "count", "field": "customers.city", "distinct": True}]), id="distinct-count"),
    pytest.param(plan(filters=[{"field": "customers.city", "op": "is_null"}]), id="null"),
    pytest.param(plan(filters=[{"field": "customers.city", "op": "is_not_null"}]), id="not-null"),
    pytest.param(plan(filters=[{"field": "customers.city", "op": "in", "value": ["Pune", "Hyderabad"]}]), id="expanded-in"),
    pytest.param(plan(filters=[{"field": "customers.name", "op": "like", "value": "A%"}]), id="like"),
    pytest.param(plan(filters=[{"field": "customers.city", "op": "eq", "value": "O'Connor ?;"}]), id="punctuation-in-bound-data"),
    pytest.param(plan(filter_groups=[
        [{"field": "customers.id", "op": "gt", "value": 3}],
        [{"field": "customers.id", "op": "lte", "value": 2}, {"field": "customers.city", "op": "ne", "value": "Pune"}],
    ]), id="and-or"),
    pytest.param(spending_plan(), id="inner-join-total-having-and-dates"),
    pytest.param(spending_plan(joins=[{"type": "left", "relationship": "customer_orders"}]), id="left-join"),
    pytest.param(plan(
        entities={"base": "customers", "related": ["orders"]},
        joins=[{"type": "inner", "relationship": "customer_orders"}],
        projections=["customers.id", "orders.id"],
    ), id="join-with-generated-projection-alias"),
    pytest.param(spending_plan(projections=[], group_by=[], metrics=[
        {"alias": "spending", "function": "avg", "field": "orders.total_amount"},
        {"alias": "lowest", "function": "min", "field": "orders.total_amount"},
        {"alias": "highest", "function": "max", "field": "orders.total_amount"},
    ]), id="avg-min-max"),
])
def test_approved_builder_payload_reaches_the_gate_unchanged(resolved):
    payload = compile_query(resolved, SCHEMA)
    report = validate_query(payload, resolved, SCHEMA)
    assert report.status == "approved", report.issues
    assert report.approved_payload is payload
    assert report.review_calls == 0


_BASE = "SELECT `customers`.`id` FROM `customers`"
_JOIN = f"{_BASE} INNER JOIN `orders` ON"


@pytest.mark.parametrize(("sql", "bindings", "limit", "code"), [
    ("DELETE FROM `customers`", (), 100, "single_select_required"),
    ("UPDATE `customers` SET `city` = ?", ("Pune",), 100, "single_select_required"),
    ("INSERT INTO `customers` (`id`) VALUES (?)", (1,), 100, "single_select_required"),
    ("CREATE TABLE `example` (`id` INT)", (), 100, "single_select_required"),
    (f"{_BASE} LIMIT ?; SELECT 1", (100,), 100, "single_select_required"),
    (f"{_BASE} LIMIT ?;", (100,), 100, "single_select_required"),
    (f"{_BASE} LIMIT ? FOR UPDATE", (100,), 100, "unsupported_syntax"),
    (f"{_BASE} LIMIT ? FOR SHARE", (100,), 100, "unsupported_syntax"),
    (f"{_BASE} LIMIT ? LOCK IN SHARE MODE", (100,), 100, "unsupported_syntax"),
    (f"{_BASE} LIMIT ? INTO @example", (100,), 100, "unsupported_syntax"),
    (f"{_BASE} LIMIT ? INTO OUTFILE 'example.txt'", (100,), 100, "unsupported_syntax"),
    ("SELECT LOAD_FILE(?) FROM `customers` LIMIT ?", ("example.txt", 100), 100, "function_not_allowed"),
    ("SELECT SLEEP(?) FROM `customers` LIMIT ?", (0, 100), 100, "function_not_allowed"),
    ("SELECT CURRENT_USER() FROM `customers` LIMIT ?", (100,), 100, "function_not_allowed"),
    ("SELECT `private_table`.`id` FROM `private_table` LIMIT ?", (100,), 100, "table_not_allowed"),
    ("SELECT `customers`.`private_field` FROM `customers` LIMIT ?", (100,), 100, "column_not_allowed"),
    ("SELECT `orders`.`id` FROM `customers` LIMIT ?", (100,), 100, "column_not_allowed"),
    ("SELECT `customers`.`id` FROM `other_database`.`customers` LIMIT ?", (100,), 100, "unsupported_syntax"),
    (f"{_BASE} CROSS JOIN `orders` LIMIT ?", (100,), 100, "join_not_allowed"),
    (f"{_BASE}, `orders` LIMIT ?", (100,), 100, "join_not_allowed"),
    (f"{_JOIN} `customers`.`id` = `orders`.`id` LIMIT ?", (100,), 100, "join_not_allowed"),
    (f"{_JOIN} `customers`.`id` = ? LIMIT ?", (1, 100), 100, "join_not_allowed"),
    (f"{_BASE} UNION SELECT `orders`.`id` FROM `orders` LIMIT ?", (100,), 100, "single_select_required"),
    (f"WITH `named` AS ({_BASE}) SELECT `named`.`id` FROM `named` LIMIT ?", (100,), 100, "unsupported_syntax"),
    (f"{_BASE} WHERE `customers`.`id` IN ({_BASE}) LIMIT ?", (100,), 100, "unsupported_syntax"),
    ("SELECT * FROM `customers` LIMIT ?", (100,), 100, "unsupported_syntax"),
    (f"{_BASE} /* read metadata */ LIMIT ?", (100,), 100, "unsupported_syntax"),
    (f"{_BASE} WHERE `customers`.`id` = 1 LIMIT ?", (100,), 100, "unsupported_syntax"),
    (_BASE, (), 100, "row_limit"),
    (f"{_BASE} LIMIT ? OFFSET ?", (100, 0), 100, "unsupported_syntax"),
    (f"{_BASE} LIMIT ?", (101,), 101, "row_limit"),
    (f"{_BASE} LIMIT ?", (100,), 10, "row_limit"),
    (f"{_BASE} LIMIT ?", (True,), 1, "row_limit"),
    (f"{_BASE} LIMIT ?", (), 100, "binding_count"),
    (f"{_BASE} LIMIT ?", (float("inf"),), 100, "invalid_binding"),
    (f"{_BASE} LIMIT ?", ([],), 100, "invalid_binding"),
    (f"{_BASE} LIMIT ?", (100,) * 513, 100, "binding_limit"),
    (f"{_BASE} LIMIT ?" + " " * 32768, (100,), 100, "query_size"),
    ("SELECT ( FROM `customers` LIMIT ?", (100,), 100, "invalid_sql"),
], ids=lambda value: value[:100].strip() if isinstance(value, str) else None)
def test_policy_rejects_each_unsafe_or_malformed_payload(sql, bindings, limit, code):
    result = validate_query(CompiledQuery(sql, bindings, limit), plan(), SCHEMA)
    assert result.status == "rejected"
    assert result.approved_payload is None
    assert (result.issues[0].stage, result.issues[0].code) == ("security", code)


@pytest.mark.parametrize(("changes", "code"), [
    ({"projections": ["customers.name"], "group_by": ["customers.name"]}, "expressions_mismatch"),
    ({"joins": [{"type": "left", "relationship": "customer_orders"}]}, "joins_mismatch"),
    ({"filters": [{"field": "customers.city", "op": "eq", "value": "Pune"}]}, "where_mismatch"),
    ({"date_ranges": []}, "where_mismatch"),
    ({"date_ranges": [{"field": "orders.order_date", "start_inclusive": "2026-10-01", "end_exclusive": "2026-11-01"}]}, "bindings_mismatch"),
    ({"group_by": ["customers.id", "customers.name"]}, "group_mismatch"),
    ({"having": [{"metric": "spending", "op": "gte", "value": 5000}]}, "having_mismatch"),
    ({"order_by": [{"metric": "spending", "direction": "asc"}]}, "order_mismatch"),
    ({"limit": 5}, "bindings_mismatch"),
    ({"metrics": [{"alias": "spending", "function": "avg", "field": "orders.total_amount"}]}, "expressions_mismatch"),
    ({"distinct": True}, "distinct_mismatch"),
])
def test_safe_query_is_rejected_when_it_changes_intent(changes, code):
    changed = compile_query(spending_plan(**changes), SCHEMA)
    result = validate_query(changed, spending_plan(), SCHEMA)
    assert result.status == "rejected" and result.approved_payload is None
    assert any(issue.stage == "semantics" and issue.code == code for issue in result.issues)


def test_equivalent_reformatted_sql_is_not_the_builder_payload():
    payload = compile_query(plan(), SCHEMA)
    rewritten = replace(payload, sql="\n" + payload.sql)
    report = validate_query(rewritten, plan(), SCHEMA)
    assert report.issues[0].code == "noncanonical_sql"
    assert report.approved_payload is None


class ScriptedReviewer:
    def __init__(self, verdict="correct"):
        self.verdict = verdict
        self.requests = []

    def review_query(self, request):
        self.requests.append(request)
        if self.verdict == "timeout":
            raise ProviderError(ProviderFailure(code="timeout", provider="mock", model="fixture"))
        return ReviewResult(
            advice=ReviewAdvice(verdict=self.verdict, reason="Internal reviewer explanation."),
            usage=TokenUsage(total_tokens=8),
        )


@pytest.mark.parametrize(("verdict", "status"), [
    ("correct", "approved"), ("incorrect", "rejected"), ("uncertain", "uncertain"), ("timeout", "uncertain"),
])
def test_optional_reviewer_reports_its_decision_and_call_usage(verdict, status):
    reviewer = ScriptedReviewer(verdict)
    payload = compile_query(plan(), SCHEMA)
    result = validate_query(
        payload, plan(), SCHEMA, reviewer=reviewer, question="Show customer IDs", available_review_calls=1,
    )
    assert result.status == status
    assert (result.approved_payload is payload) == (verdict == "correct")
    assert result.review_calls == len(reviewer.requests) == 1
    assert reviewer.requests[0].sql == payload.sql.strip()
    assert json.loads(reviewer.requests[0].bound_values_json) == [100]
    assert result.review_usage.total_tokens == (None if verdict == "timeout" else 8)
    assert "Internal reviewer explanation" not in repr(result)


@pytest.mark.parametrize(("question", "budget", "code"), [
    ("Show customer IDs", 0, "review_budget"),
    ("", 1, "review_question"),
])
def test_requested_review_cannot_pass_without_context_and_budget(question, budget, code):
    reviewer = ScriptedReviewer()
    result = validate_query(
        compile_query(plan(), SCHEMA), plan(), SCHEMA,
        reviewer=reviewer, question=question, available_review_calls=budget,
    )
    assert result.status == "uncertain" and result.issues[0].code == code
    assert not reviewer.requests and result.approved_payload is None


@pytest.mark.parametrize("candidate", [
    CompiledQuery(f"{_BASE} LIMIT ? FOR UPDATE", (100,), 100),
    compile_query(plan(projections=["customers.city"]), SCHEMA),
])
def test_no_reviewer_can_override_deterministic_rejection(candidate):
    reviewer = ScriptedReviewer("correct")
    result = validate_query(
        candidate, plan(), SCHEMA, reviewer=reviewer, question="Show customer IDs", available_review_calls=1,
    )
    assert result.status == "rejected" and result.approved_payload is None
    assert not reviewer.requests
