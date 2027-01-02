from datetime import date
from itertools import permutations
import json

import mysql.connector
import pytest

from server.config.settings import AppSettings
from server.core.query_pipeline import QueryPipeline
from server.core.query_validation import ValidationIssue, ValidationResult, approved_payload
from server.core.schema_context import SchemaCache
from server.database.execution_errors import QueryExecutionError, classify_mysql_error
from server.database.executor import ExecutionResult
from server.llm.mock import MockProvider
from server.llm.provider import ProviderError
from server.models.intent import IntentResponse, QueryPlan
from server.models.provider import ProviderFailure
from server.models.review import ReviewAdvice, ReviewResult
from server.models.schema import Column, SchemaSnapshot, Table


def schema(city="city"):
    return SchemaSnapshot((Table("customers", (
        Column("id", "int", False), Column(city, "varchar", True), Column("name", "varchar", False),
    )),))


def plan(**fields):
    return QueryPlan.model_validate({"operation": "select", "entities": {"base": "customers"}, **fields})


COUNT = plan(metrics=({"alias": "n", "function": "count"},))
INCOMPLETE = plan(projections=("customers.id",), metrics=({"alias": "n", "function": "count"},))
GROUPED = INCOMPLETE.model_copy(update={"group_by": ("customers.id",)})


class RecordingProvider(MockProvider):
    def __init__(self, *responses):
        super().__init__(IntentResponse(status="plan", plan=item) if isinstance(item, QueryPlan) else item for item in responses)
        self.requests = []

    def generate_intent(self, request):
        self.requests.append(request)
        return super().generate_intent(request)


class RecordingExecutor:
    def __init__(self, *, failures=(), rows=((5,),)):
        self.failures = iter(failures)
        self.rows = rows
        self.payloads = []

    def execute(self, validation):
        payload = approved_payload(validation)
        assert payload is not None
        self.payloads.append(payload)
        failure = next(self.failures, None)
        if failure is not None:
            raise QueryExecutionError(classify_mysql_error(
                mysql.connector.Error(errno=failure, msg="private database error and SQL"), statement_started=True,
            ))
        return ExecutionResult(("n",), self.rows, False, 1.0, payload)


def pipeline(provider, executor, *, cache=None, reviewer=None, **limits):
    return QueryPipeline(
        provider, cache or SchemaCache(schema), executor, settings=AppSettings(**limits), reviewer=reviewer,
    )


@pytest.mark.parametrize(("rows", "code"), [(((5,),), "rows"), ((), "empty")])
def test_valid_plan_executes_once_and_empty_rows_are_success(rows, code):
    provider = RecordingProvider(COUNT)
    executor = RecordingExecutor(rows=rows)
    result = pipeline(provider, executor).submit("How many customers are there?")
    assert (result.status, result.code) == ("success", code)
    assert (result.model_calls, result.corrections) == (1, 0)
    assert result.execution.rows == rows
    assert len(executor.payloads) == 1
    assert set(dict(result.stage_ms)) == {"schema_retrieval", "intent", "model", "sql_compilation", "sql_validation", "mysql_execution"}
    assert all(ms >= 0 for _, ms in result.stage_ms)


def test_grouping_correction_rebuilds_and_revalidates_before_first_execution():
    provider = RecordingProvider(INCOMPLETE, GROUPED)
    executor = RecordingExecutor()
    result = pipeline(provider, executor).submit("Count customers by ID")
    assert result.status == "success" and result.corrections == 1
    assert len(executor.payloads) == 1 and "GROUP BY" in executor.payloads[0].sql
    correction = provider.requests[1]
    assert correction.previous_plan == INCOMPLETE
    assert correction.question == provider.requests[0].question
    assert "GROUP BY" in correction.correction_feedback
    assert [event.action for event in result.events] == ["correct", "execute"]


def test_invalid_filter_type_can_be_corrected_without_changing_its_value():
    original = plan(projections=("customers.id",), filters=({"field": "customers.id", "op": "eq", "value": "2"},))
    repaired = plan(projections=("customers.id",), filters=({"field": "customers.id", "op": "eq", "value": 2},))
    provider = RecordingProvider(original, repaired)
    executor = RecordingExecutor()
    result = pipeline(provider, executor).submit("Find customer ID 2")
    assert result.status == "success" and result.corrections == 1
    assert executor.payloads[0].parameters == (2, 100)


def test_schema_drift_uses_sanitized_feedback_and_refreshes_metadata():
    snapshots = iter((schema(), schema("home_city")))
    original = plan(projections=("customers.city",))
    repaired = plan(projections=("customers.home_city",))
    provider = RecordingProvider(original, repaired)
    executor = RecordingExecutor(failures=(1054,))
    result = pipeline(provider, executor, cache=SchemaCache(lambda: next(snapshots))).submit("List customer cities")
    assert result.status == "success" and result.corrections == 1
    assert len(executor.payloads) == 2
    assert "`customers`.`home_city`" in executor.payloads[-1].sql
    assert '"name":"home_city"' in provider.requests[-1].schema_context
    assert "private" not in provider.requests[-1].correction_feedback


@pytest.mark.parametrize(("number", "status", "code"), [
    (1142, "rejected", "database_permission"),
    (1792, "rejected", "database_permission"),
    (3024, "failed", "database_timeout"),
    (2013, "failed", "database_connection"),
    (1064, "failed", "database_error"),
])
def test_operational_and_policy_errors_do_not_call_the_model_again(number, status, code):
    provider = RecordingProvider(COUNT)
    executor = RecordingExecutor(failures=(number,))
    result = pipeline(provider, executor).submit("How many customers?")
    assert (result.status, result.code) == (status, code)
    assert len(provider.requests) == len(executor.payloads) == 1
    assert result.corrections == 0


@pytest.mark.parametrize("code", ["quota_exceeded", "invalid_response", "timeout"])
def test_initial_provider_failure_never_executes(code):
    provider = RecordingProvider(ProviderFailure(code=code, provider="mock", model="fixture"))
    executor = RecordingExecutor()
    result = pipeline(provider, executor).submit("How many customers?")
    assert (result.status, result.code, result.model_calls) == ("failed", code, 1)
    assert not executor.payloads
    assert set(dict(result.stage_ms)) == {"schema_retrieval", "intent", "model"}


def test_repeated_recovery_candidate_is_not_executed_again():
    provider = RecordingProvider(COUNT, COUNT)
    executor = RecordingExecutor(failures=(1055,))
    result = pipeline(provider, executor).submit("How many customers?")
    assert (result.status, result.code, result.corrections) == ("failed", "repeated_candidate", 1)
    assert len(executor.payloads) == 1 and len(provider.requests) == 2


def test_validation_and_execution_failures_share_three_corrections():
    fields = ("customers.id", "customers.city", "customers.name")
    original = INCOMPLETE.model_copy(update={"projections": fields})
    options = [original.model_copy(update={"group_by": group}) for group in list(permutations(fields))[:3]]
    provider = RecordingProvider(original, *options)
    executor = RecordingExecutor(failures=(1055, 1055, 1055))
    result = pipeline(provider, executor).submit("Count customers grouped by ID, city and name")
    assert (result.status, result.code) == ("failed", "correction_budget")
    assert (result.model_calls, result.corrections, len(executor.payloads)) == (4, 3, 3)


@pytest.mark.parametrize(("budget", "expected_calls", "expected_review"), [(1, 1, 0), (2, 2, 1)])
def test_optional_review_shares_the_turn_budget(budget, expected_calls, expected_review):
    class Reviewer:
        calls = 0

        def review_query(self, request):
            self.calls += 1
            return ReviewResult(advice=ReviewAdvice(verdict="correct", reason="Matches."))

    reviewer = Reviewer()
    provider = RecordingProvider(COUNT)
    executor = RecordingExecutor(failures=(1055,))
    result = pipeline(provider, executor, reviewer=reviewer, max_llm_calls_per_turn=budget).submit("How many customers?")
    assert result.status == "failed" and result.corrections == 0
    assert result.code == ("review_budget" if budget == 1 else "model_budget")
    assert (result.model_calls, reviewer.calls, len(executor.payloads)) == (expected_calls, expected_review, expected_review)


@pytest.mark.parametrize(("changed", "code"), [
    (plan(projections=("customers.hidden",)), "correction_schema"),
    (plan(projections=("customers.id",), filters=({"field": "customers.city", "op": "eq", "value": "Hyderabad"},)), "correction_intent"),
])
def test_correction_cannot_bypass_schema_or_change_filter(changed, code):
    original = plan(projections=("customers.id",), filters=({"field": "customers.city", "op": "eq", "value": "Pune"},))
    executor = RecordingExecutor(failures=(1055,))
    result = pipeline(RecordingProvider(original, changed), executor).submit("List IDs in Pune")
    assert (result.status, result.code) == ("rejected", code)
    assert len(executor.payloads) == 1


def test_quota_failure_during_correction_does_not_retry():
    provider = RecordingProvider(INCOMPLETE, ProviderFailure(code="quota_exceeded", provider="mock", model="fixture"))
    executor = RecordingExecutor()
    result = pipeline(provider, executor).submit("Count customers by ID")
    assert (result.status, result.code, result.model_calls) == ("failed", "quota_exceeded", 2)
    assert not executor.payloads


def test_intent_clarification_does_not_execute_or_use_a_model_call():
    provider = RecordingProvider()
    executor = RecordingExecutor()
    result = pipeline(provider, executor).submit("Show recent customers")
    assert result.status == "clarification" and result.model_calls == 0
    assert not provider.requests and not executor.payloads


def test_follow_up_keeps_the_last_executed_plan_after_a_failed_turn():
    next_plan = plan(projections=("customers.id",))
    provider = RecordingProvider(COUNT, next_plan, COUNT)
    executor = RecordingExecutor(failures=(None, 3024, None))
    workflow = pipeline(provider, executor)
    assert workflow.submit("How many customers?").status == "success"
    assert workflow.submit("List customer IDs").status == "failed"
    assert workflow.submit("And how many overall?", follow_up=True).status == "success"
    assert provider.requests[-1].follow_up.plan == COUNT


def test_security_issue_takes_precedence_over_a_recoverable_validation_issue(monkeypatch):
    import server.core.query_pipeline as module

    monkeypatch.setattr(module, "validate_query", lambda *args, **kwargs: ValidationResult("rejected", (
        ValidationIssue("semantics", "group_mismatch", "Wrong grouping"),
        ValidationIssue("security", "unauthorized_object", "Unauthorized object"),
    )))
    provider = RecordingProvider(COUNT)
    executor = RecordingExecutor()
    result = pipeline(provider, executor).submit("How many customers?")
    assert result.status == "rejected" and result.code == "unauthorized_object" and result.corrections == 0
    assert len(provider.requests) == 1 and not executor.payloads


@pytest.mark.parametrize("limits, expected", [
    ({"schema_small_max_columns": 3}, 1),
    ({"schema_small_max_columns": 2}, 2),
])
def test_schema_routing(limits, expected):
    from server.models.schema_selection import TableSelection, SelectedTable
    selection = TableSelection(selected_tables=(SelectedTable(name="customers", columns=("id",)),))
    provider = RecordingProvider(*([selection] if expected == 2 else []), COUNT)
    result = pipeline(provider, RecordingExecutor(), **limits).submit("How many customers?")
    assert result.status == "success"
    assert result.model_calls == len(result.usage) == expected
    assert ('"name":"city"' in provider.requests[0].schema_context) == (expected == 1)


@pytest.mark.parametrize("limit, expected, calls", [(4, "success", 4), (3, "model_budget", 3)])
def test_schema_recovery_budget(limit, expected, calls):
    from server.models.schema_selection import TableSelection, SelectedTable
    selection = TableSelection(selected_tables=(SelectedTable(name="customers", columns=("id",)),))
    catalog = IntentResponse(status="schema_required", action="get_schema_catalog", reason="Find city")
    details = IntentResponse(status="schema_required", action="get_table_schema", reason="Need city", tables=("customers",))
    provider = RecordingProvider(selection, catalog, details, plan(projections=("customers.city",)))
    executor = RecordingExecutor()
    result = pipeline(provider, executor, schema_small_max_columns=2, max_llm_calls_per_turn=limit).submit("List cities")
    assert result.model_calls == len(result.usage) == calls
    assert result.model_stages == ("selection", "intent", "recovery", "recovery")[:calls]
    assert result.schema_expansions == 2
    assert "catalog" in provider.requests[1].schema_context
    assert len(executor.payloads) == int(expected == "success")
    assert (result.status if result.status == "success" else result.code) == expected


@pytest.mark.parametrize("name, code", [("customers", "schema_no_progress"), ("private", "schema_unknown_table")])
def test_schema_access_failure(name, code):
    access = IntentResponse(status="schema_required", action="get_table_schema", reason="Need data", tables=(name,))
    executor = RecordingExecutor()
    result = pipeline(RecordingProvider(access), executor).submit("Show cities")
    assert result.code == code and result.model_calls == 1
    assert not executor.payloads


@pytest.mark.parametrize("name, columns", [("private", ("id",)), ("customers", ("private",)), ("customers", ())])
def test_invalid_selector_uses_authorized_fallback(name, columns):
    from server.models.schema_selection import TableSelection, SelectedTable
    selection = TableSelection(selected_tables=(SelectedTable(name=name, columns=columns),))
    provider = RecordingProvider(selection, COUNT)
    result = pipeline(provider, RecordingExecutor(), schema_small_max_columns=2).submit("Count customers")
    assert result.status == "success" and result.schema_expansions == 1
    assert "private" not in provider.requests[0].schema_context
    assert '"name":"city"' in provider.requests[0].schema_context


def test_selector_quota_failure_does_not_retry():
    failure = ProviderFailure(code="quota_exceeded", provider="mock", model="test")
    executor = RecordingExecutor()
    result = pipeline(RecordingProvider(failure), executor, schema_small_max_columns=2).submit("Count customers")
    assert result.code == "quota_exceeded" and result.model_calls == 1
    assert not executor.payloads


def test_invalid_planner_reply_on_partial_schema_retries_with_catalog():
    from server.models.schema_selection import TableSelection, SelectedTable

    selection = TableSelection(selected_tables=(SelectedTable(name="customers", columns=("id",)),))
    invalid = ProviderFailure(code="invalid_response", provider="mock", model="test")
    details = IntentResponse(status="schema_required", action="get_table_schema", tables=("customers",), reason="Need city")
    provider = RecordingProvider(selection, invalid, details, plan(projections=("customers.city",)))
    executor = RecordingExecutor()
    result = pipeline(provider, executor, schema_small_max_columns=2).submit("List cities")

    assert result.status == "success"
    assert result.model_stages == ("selection", "intent", "recovery", "recovery")
    assert result.schema_expansions == 2
    first, retry, expanded = (json.loads(request.schema_context) for request in provider.requests)
    assert first["schema_is_partial"] and "catalog" not in first
    assert retry["catalog"] == [{"name": "customers", "columns": ["id", "city", "name"]}]
    assert "schema_is_partial" not in expanded
    assert len(executor.payloads) == 1


@pytest.mark.parametrize("page_bytes, succeeds", [(64000, True), (100, False)])
def test_full_schema_fallback_after_two_invalid_planner_replies(page_bytes, succeeds):
    from server.models.schema_selection import TableSelection, SelectedTable

    selection = TableSelection(selected_tables=(SelectedTable(name="customers", columns=("id",)),))
    invalid = ProviderFailure(code="invalid_response", provider="mock", model="test")
    final = plan(projections=("customers.city",)) if succeeds else invalid
    provider = RecordingProvider(selection, invalid, invalid, final)
    executor = RecordingExecutor()
    result = pipeline(provider, executor, schema_small_max_columns=2,
                      schema_catalog_page_bytes=page_bytes).submit("List cities")

    assert (result.status == "success") is succeeds
    assert result.schema_expansions == (2 if succeeds else 1)
    assert len(executor.payloads) == int(succeeds)
    if succeeds:
        context = json.loads(provider.requests[-1].schema_context)
        assert "schema_is_partial" not in context and "catalog" not in context
    else:
        assert result.code == "invalid_response" and len(provider.requests) == 3
        assert json.loads(provider.requests[-1].schema_context)["schema_reply_invalid"]


def test_catalog_format_retry_recovers_without_full_schema_fallback():
    from server.models.schema_selection import TableSelection, SelectedTable

    selection = TableSelection(selected_tables=(SelectedTable(name="customers", columns=("id",)),))
    catalog = IntentResponse.model_validate_json('{"status":"schema_required","action":"get_schema_catalog"}')
    details = IntentResponse.model_validate_json(
        '{"status":"schema_required","action":"get_table_schema","tables":["customers"],"message":"Need city"}'
    )
    invalid = ProviderFailure(code="invalid_response", provider="mock", model="test")
    provider = RecordingProvider(selection, catalog, invalid, details, plan(projections=("customers.city",)))
    executor = RecordingExecutor()
    result = pipeline(provider, executor, schema_small_max_columns=2,
                      schema_catalog_page_bytes=100).submit("List cities")

    assert result.status == "success" and result.schema_expansions == 2
    assert result.model_stages == ("selection", "intent", "recovery", "recovery", "recovery")
    assert json.loads(provider.requests[-2].schema_context)["schema_reply_invalid"]
    assert "schema_reply_invalid" not in json.loads(provider.requests[-1].schema_context)
    assert len(executor.payloads) == 1


def test_gemini_planner_retries_unavailable_within_model_budget(monkeypatch):
    provider = RecordingProvider(COUNT)
    generate = provider.generate_intent
    requests = []

    def temporarily_unavailable(request):
        requests.append(request)
        if len(requests) == 1:
            raise ProviderError(ProviderFailure(code="unavailable", provider="gemini", model="test"))
        return generate(request)

    monkeypatch.setattr(provider, "generate_intent", temporarily_unavailable)
    result = pipeline(provider, RecordingExecutor(), max_llm_calls_per_turn=2).submit("Count customers")
    assert result.status == "success" and result.model_stages == ("intent", "intent")
    assert result.model_calls == 2 and result.schema_expansions == 0
    assert requests[0] == requests[1]


def test_repeated_catalog_request_fails_without_execution():
    catalog = IntentResponse(status="schema_required", action="get_schema_catalog", reason="Find city")
    executor = RecordingExecutor()
    result = pipeline(RecordingProvider(catalog, catalog), executor).submit("List cities")
    assert result.code == "schema_no_progress" and result.model_calls == 2
    assert not executor.payloads


def test_expansion_limit():
    catalog = IntentResponse(status="schema_required", action="get_schema_catalog", reason="Find city")
    details = IntentResponse(status="schema_required", action="get_table_schema", reason="Need city", tables=("customers",))
    from server.models.schema_selection import TableSelection, SelectedTable
    selection = TableSelection(selected_tables=(SelectedTable(name="customers", columns=("id",)),))
    provider = RecordingProvider(selection, catalog, details)
    result = pipeline(provider, RecordingExecutor(), schema_small_max_columns=2, schema_max_expansions=1).submit("List cities")
    assert result.code == "schema_recovery_exhausted" and result.model_calls == 3


@pytest.mark.parametrize("table, column, question", [
    ("inventory", "store_id", "How many physical inventory copies are in store 2?"),
    ("payment", "amount", "How many payments are for at least $9.00?"),
    ("dept_emp", "from_date", "How many department assignment records started in 1999?"),
])
def test_large_schema_recovers_missing_domain_table(table, column, question):
    from server.models.schema_selection import TableSelection, SelectedTable
    from server.models.schema import Key
    filler = tuple(Table(f"other_{i}", (Column("id", "int", False),)) for i in range(100))
    data_type = {"store_id": "int", "amount": "decimal", "from_date": "date"}[column]
    domain = Table(table, (Column("id", "int", False), Column(column, data_type, False)),
                   (Key("pk", "primary", ("id",)),))
    snapshot = SchemaSnapshot((*filler, domain))
    selection = TableSelection(selected_tables=(SelectedTable(name="other_0", columns=("id",)),))
    access = IntentResponse(status="schema_required", action="get_table_schema", tables=(table,), reason="Missing metadata")
    field = f"{table}.{column}"
    predicate = {
        "store_id": {"filters": ({"field": field, "op": "eq", "value": 2},)},
        "amount": {"filters": ({"field": field, "op": "gte", "value": 9},)},
        "from_date": {"date_ranges": ({"field": field, "start_inclusive": date(1999, 1, 1), "end_exclusive": date(2000, 1, 1)},)},
    }[column]
    query = QueryPlan.model_validate({"operation": "select", "entities": {"base": table},
                                      "metrics": ({"alias": "n", "function": "count"},), **predicate})
    provider = RecordingProvider(selection, access, query)
    result = pipeline(provider, RecordingExecutor(), cache=SchemaCache(lambda: snapshot)).submit(question)
    assert result.status == "success"
    assert result.model_stages == ("selection", "intent", "recovery")
    assert table not in provider.requests[0].schema_context
    assert table in provider.requests[1].schema_context and column in provider.requests[1].schema_context
    assert "other_0" in provider.requests[1].schema_context


def test_paged_selector_merges_all_pages():
    from server.models.schema_selection import TableSelection, SelectedTable
    snapshot = SchemaSnapshot(tuple(Table(name, (Column("id", "int", False),)) for name in ("customers", "orders")))
    selection = TableSelection(selected_tables=(SelectedTable(name="customers", columns=("id",)),))
    provider = RecordingProvider(selection, TableSelection(selected_tables=()), COUNT)
    result = pipeline(provider, RecordingExecutor(), cache=SchemaCache(lambda: snapshot),
                      schema_small_max_tables=1, schema_catalog_page_bytes=100).submit("Count customers")
    assert result.status == "success"
    assert result.model_stages == ("selection", "selection", "intent")
