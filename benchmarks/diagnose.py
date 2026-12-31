"""Replay failed public-fixture cases and record stage-level evidence."""

import argparse
from dataclasses import asdict
from datetime import UTC, datetime
import json
from pathlib import Path
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from benchmarks.evaluate import BENCHMARKS, check_fixture, checkpoint, encode_cell, evaluate_case
from server.config.settings import AppSettings, ReaderSettings
from server.core import query_pipeline
from server.database.execution_errors import QueryExecutionError
from server.database.executor import ReadOnlyExecutor
from server.llm.ollama import OllamaProvider
from server.models.intent import IntentResponse


def inspect_reply(response):
    if response.is_error:
        return {"stage": "ollama_http", "http_status": response.status_code}
    try:
        body = response.json()
    except ValueError:
        return {"stage": "ollama_envelope", "issue": "Response body is not JSON."}
    if not isinstance(body, dict):
        return {"stage": "ollama_envelope", "issue": "Response JSON is not an object."}
    context = {"done_reason": body.get("done_reason")}
    if body.get("done") is not True or body.get("done_reason") == "length" or "error" in body:
        return {"stage": "ollama_envelope", "issue": "Ollama did not complete the generation successfully.", **context}
    message = body.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        return {"stage": "ollama_message", "issue": "Model message is missing or empty.", **context}
    try:
        intent = IntentResponse.model_validate_json(content)
    except ValidationError as error:
        issues = error.errors(include_input=False, include_context=False, include_url=False)
        stage = "ollama_json" if issues[0]["type"] == "json_invalid" else "plan_contract"
        event = {"stage": stage, "issues": issues, **context}
        if stage == "plan_contract":
            event["candidate"] = json.loads(content)
        return event
    return {"stage": "ollama_intent", "intent": intent.model_dump(mode="json", exclude_defaults=True), **context}


class TraceTransport(httpx.BaseTransport):
    def __init__(self, events):
        self.events = events
        self.transport = httpx.HTTPTransport(trust_env=False)

    def handle_request(self, request):
        response = self.transport.handle_request(request)
        response.read()
        request_payload = json.loads(request.content)
        request_data = json.loads(request_payload["messages"][-1]["content"])
        event = inspect_reply(response)
        event["input"] = request_data["question"]
        if "correction_feedback" in request_data:
            event["correction_feedback"] = request_data["correction_feedback"]
        if "catalog" in request_data:
            schema = request_data["catalog"]
            event["stage"] = "selection"
        else:
            schema = json.loads(request_data["schema_context"])["schema"]
        event["schema_tables"] = [table["name"] for table in schema["tables"]]
        self.events.append(event)
        return response

    def close(self):
        self.transport.close()


def trace_case(app, reader, case, expected):
    events = []
    provider = OllamaProvider(
        model=app.llm_model, base_url=str(app.ollama_base_url),
        timeout_seconds=app.llm_timeout_seconds, think=app.ollama_think,
        transport=TraceTransport(events),
    )
    pipeline = query_pipeline.create_query_pipeline(app, reader, provider=provider)
    compile_query = query_pipeline.compile_query
    validate_query = query_pipeline.validate_query
    execute = ReadOnlyExecutor.execute

    def record_compile(*args, **kwargs):
        try:
            payload = compile_query(*args, **kwargs)
        except query_pipeline.QueryBuildError as error:
            events.append({"stage": "sql_compile", "issue": str(error)})
            raise
        events.append({"stage": "sql_compile", "sql": payload.sql, "bindings": [encode_cell(cell) for cell in payload.parameters]})
        return payload

    def record_validation(*args, **kwargs):
        result = validate_query(*args, **kwargs)
        events.append({"stage": "sql_validation", "status": result.status, "issues": [asdict(issue) for issue in result.issues]})
        return result

    def record_mysql(executor, validation):
        try:
            result = execute(executor, validation)
        except QueryExecutionError as error:
            events.append({"stage": "mysql_execution", "failure": asdict(error.failure)})
            raise
        events.append({"stage": "mysql_execution", "row_count": len(result.rows)})
        return result

    with patch.object(query_pipeline, "compile_query", record_compile), patch.object(
        query_pipeline, "validate_query", record_validation,
    ), patch.object(ReadOnlyExecutor, "execute", record_mysql):
        outcome = evaluate_case(pipeline, case, expected)
    outcome["trace"] = events
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Use a new diagnostic output path.")
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    reader, app = ReaderSettings.from_env(), AppSettings.from_env()
    if reader.database.lower() != "sakila" or baseline["database"] != "sakila":
        parser.error("This diagnostic records plans and bindings only on the public Sakila fixture.")
    if app.llm_provider != "ollama" or app.llm_model != baseline["model"]:
        parser.error("Use the same Ollama model as the baseline.")
    key = json.loads((BENCHMARKS / "expected" / "sakila.json").read_text(encoding="utf-8"))
    mysql_version = check_fixture(reader, key)
    cases = {case["id"]: case for case in json.loads((BENCHMARKS / "cases.json").read_text(encoding="utf-8"))["cases"]}
    failed = [case for case in baseline["cases"] if not case["passed"]]
    failed.sort(key=lambda case: not any(turn.get("code") == "invalid_response" for turn in case["turns"]))
    report = {
        "baseline": args.baseline.name, "database": "sakila", "mysql_version": mysql_version,
        "model": app.llm_model, "started_at": datetime.now(UTC).isoformat(),
        "planned_cases": len(failed), "complete": False, "cases": [],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    checkpoint(args.output, report)
    for original in failed:
        case_id = original["id"]
        result = trace_case(app, reader, cases[case_id], key["answers"][case_id])
        result["baseline_failures"] = [{"code": turn.get("code"), "failure": turn["failure"]} for turn in original["turns"] if turn["failure"]]
        report["cases"].append(result)
        checkpoint(args.output, report)
        stages = [event["stage"] for event in result["trace"]]
        print(f"{len(report['cases'])}/{len(failed)} {case_id}: {' -> '.join(stages)}", flush=True)
    report["complete"] = True
    report["finished_at"] = datetime.now(UTC).isoformat()
    checkpoint(args.output, report)


if __name__ == "__main__":
    main()
