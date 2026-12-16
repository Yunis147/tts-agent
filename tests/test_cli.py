from datetime import date
import json

import pytest

from server.cli import run_cli
from server.config.settings import AppSettings
from server.core.query_pipeline import QueryPipeline
from server.core.query_validation import approved_payload
from server.core.schema_context import SchemaCache
from server.database.executor import ExecutionResult
from server.llm.mock import MockProvider
from server.models.intent import IntentResponse, QueryPlan
from server.models.provider import ProviderResult, TokenUsage
from server.models.schema import Column, SchemaSnapshot, Table


def _session(city, *, clarification_only=False, repetitions=1):
    schema = SchemaSnapshot(tables=(
        Table("customers", (Column("name", "varchar", False), Column("city", "varchar", False))),
        Table("orders", (Column("id", "int", False), Column("order_date", "date", False))),
    ))
    listing = QueryPlan.model_validate({
        "operation": "select", "entities": {"base": "customers"}, "projections": ("customers.name",),
        "filters": ({"field": "customers.city", "op": "eq", "value": city},),
    })
    count = QueryPlan.model_validate({
        "operation": "select", "entities": {"base": "orders"},
        "metrics": ({"alias": "n", "function": "count"},),
        "date_ranges": ({"field": "orders.order_date", "start_inclusive": date(2026, 11, 1), "end_exclusive": date(2026, 12, 1)},),
    })

    class Recorder(MockProvider):
        def __init__(self):
            responses = [
                ProviderResult(provider="mock", model="test", usage=TokenUsage(total_tokens=12), intent=IntentResponse(status="plan", plan=listing)),
                IntentResponse(status="plan", plan=listing),
                IntentResponse(status="plan", plan=count),
            ]
            super().__init__((responses[-1:] if clarification_only else responses) * repetitions)
            self.requests = []

        def generate_intent(self, request):
            self.requests.append(request)
            return super().generate_intent(request)

    class Executor:
        def execute(self, validation):
            payload = approved_payload(validation)
            if "`orders`" in payload.sql:
                return ExecutionResult(("n",), ((4,),), True, 2.5, payload)
            return ExecutionResult(("name",), (("Private\x1b[31m",),), False, 2.5, payload)

    reads = []

    def load():
        reads.append(1)
        return schema

    provider = Recorder()
    return QueryPipeline(provider, SchemaCache(load), Executor(), settings=AppSettings()), provider.requests, reads


def _run(pipeline, audit_path, inputs):
    messages = []
    prompts = []
    commands = iter(inputs)

    def read(prompt):
        prompts.append(prompt)
        item = next(commands, EOFError())
        if isinstance(item, BaseException):
            raise item
        return item

    run_cli(pipeline, model="test", audit_path=audit_path, read=read, write=messages.append)
    return "\n".join(messages), prompts


def test_cli_shows_sql_and_usage_and_keeps_audit_free_of_content(tmp_path):
    pipeline, requests, reads = _session("SecretCity")
    audit = tmp_path / "audit.jsonl"
    output, prompts = _run(pipeline, audit, [
        "/history", "List customers in SecretCity", "/followup Sort by name", "/history", "/exit",
    ])
    assert "No queries executed" in output
    assert "Model calls: 1" in output and "Tokens reported: 12 (1/1 calls)" in output
    assert "Executed SQL:" in output and "Rows: 1" in output and "2.5 ms" in output
    assert "(<redacted>, 100)" in output and "SecretCity" not in output
    assert "Private\\x1b[31m" in output and "\x1b" not in output
    assert output.count("Bound values:") == 4
    assert len(requests) == 2 and len(reads) == 1
    assert requests[1].follow_up.question == requests[0].question
    raw = audit.read_text(encoding="utf-8")
    assert all(value not in raw for value in ("SecretCity", "Private", "SELECT", "Sort by name"))
    records = [json.loads(line) for line in raw.splitlines()]
    assert [record["reported_tokens"] for record in records] == [12, 0]
    assert records[0]["actions"] == ["execute"] and len(prompts) == 5


def test_clarification_cancellation_and_eof_are_local(tmp_path):
    pipeline, requests, _ = _session("Pune", clarification_only=True)
    output, prompts = _run(pipeline, tmp_path / "audit", [
        "/followup Pune only", "How many recent orders?", "/followup wrong command", "/cancel",
        "How many recent orders?", "November 2026", KeyboardInterrupt(), EOFError(),
    ])
    assert "Start with a question" in output and "Answer the clarification" in output
    assert "Row limit reached" in output and "Current question cancelled." in output
    assert len(requests) == 1 and requests[0].clarifications[0].answer == "November 2026"
    assert "Clarification> " in prompts
    separate, _, _ = _session("Pune")
    isolated, _ = _run(separate, tmp_path / "new-audit", ["/history", "/exit"])
    assert "No queries executed" in isolated


@pytest.mark.parametrize("command", ["/typo", "/exit now", "/history 2", "/followup"])
def test_unknown_or_incomplete_commands_do_not_call_provider(command, tmp_path):
    pipeline, requests, _ = _session("Pune")
    _run(pipeline, tmp_path / "audit", [command, "/exit"])
    assert not requests and not (tmp_path / "audit").exists()


def test_audit_write_error_does_not_hide_result(tmp_path):
    pipeline, requests, _ = _session("Pune")
    output, _ = _run(pipeline, tmp_path, ["List customers in Pune", "/exit"])
    assert "Could not append the audit record" in output
    assert "Rows: 1" in output and len(requests) == 1


def test_query_context_keeps_only_mentioned_date_ranges(tmp_path):
    pipeline, requests, _ = _session("Pune", clarification_only=True)
    _run(pipeline, tmp_path / "audit", ["Count orders last month", "/exit"])
    context = json.loads(requests[0].schema_context)
    assert set(context["calendar"]["ranges_start_inclusive_end_exclusive"]) == {"last month"}


def test_history_keeps_twenty_executions_without_new_model_calls(tmp_path):
    pipeline, requests, reads = _session("Pune", clarification_only=True, repetitions=21)
    output, _ = _run(pipeline, tmp_path / "audit", ["Count orders in November 2026"] * 21 + ["/history", "/exit"])
    assert len(requests) == 21 and len(reads) == 1
    assert "\n20. SELECT" in output and "\n21. SELECT" not in output
    assert len((tmp_path / "audit").read_text(encoding="utf-8").splitlines()) == 21
