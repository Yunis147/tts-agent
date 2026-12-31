"""Score the recorded benchmark conversations against an independent MySQL answer key."""

import argparse
from collections import Counter
from datetime import UTC, date, datetime, time
from decimal import Decimal
import json
from pathlib import Path
import re
from time import perf_counter

from server.config.settings import AppSettings, ReaderSettings
from server.core.query_pipeline import PipelineResult, create_query_pipeline
from server.database.connection import reader_engine


BENCHMARKS = Path(__file__).resolve().parent


def encode_cell(value):
    if isinstance(value, Decimal):
        return {"type": "decimal", "value": str(value)}
    if isinstance(value, (datetime, date, time)):
        return {"type": type(value).__name__, "value": value.isoformat()}
    return value


def comparison_row(row):
    def comparable(cell):
        if isinstance(cell, dict):
            if cell["type"] == "decimal":
                return "number", Decimal(cell["value"])
            return cell["type"], cell["value"]
        if isinstance(cell, (int, float)) and not isinstance(cell, bool):
            return "number", Decimal(str(cell))
        return type(cell).__name__, cell

    return tuple(comparable(cell) for cell in row)


def compare_rows(expected, actual, *, ordered):
    if len(expected) != len(actual):
        return f"Row count differs (expected {len(expected)}, got {len(actual)})."
    if Counter(map(len, expected)) != Counter(map(len, actual)):
        return "Returned columns differ in number."
    expected_rows = list(map(comparison_row, expected))
    actual_rows = list(map(comparison_row, actual))
    if Counter(expected_rows) != Counter(actual_rows):
        return "Returned row values differ."
    if ordered and expected_rows != actual_rows:
        return "Returned rows are in the wrong order."
    return None


def score_turn(expected, result: PipelineResult):
    outcome = expected["expect"]
    if result.status == "failed":
        return f"{result.code}: {result.message}"
    if outcome == "rejection":
        if result.status == "rejected" and result.code == "unsupported" and result.execution is None:
            return None
        return f"Expected rejection without execution ({expected['reason']}), got {result.status}: {result.message}"
    if outcome == "clarification":
        if result.status != "clarification" or result.execution is not None:
            return f"Expected clarification without execution, got {result.status}: {result.message}"
        if not any(re.search(pattern, result.message, re.IGNORECASE) for pattern in expected["clarify_patterns"]):
            return f"Clarification missed the requested detail: {expected['clarify_about']}"
        return None
    if result.status != "success" or result.execution is None:
        return f"Expected a result, got {result.status}: {result.message}"
    actual = [[encode_cell(cell) for cell in row] for row in result.execution.rows]
    return compare_rows(expected["rows"], actual, ordered=expected["ordered"])


def evaluate_case(pipeline, case, expected_turns):
    turns = []
    previous_status = None
    for turn, expected in zip(case["turns"], expected_turns, strict=True):
        question = turn["input"]
        follow_up = question.startswith("/followup ")
        needs_clarification = bool(turns and turns[-1]["expected"]["expect"] == "clarification")
        if (follow_up and previous_status != "success") or (
            needs_clarification and previous_status != "clarification"
        ):
            turns.append({"input": question, "expected": expected, "status": "skipped", "failure": "Prior turn did not establish the required session state."})
            continue
        started = perf_counter()
        result = pipeline.submit(question.removeprefix("/followup "), follow_up=follow_up)
        elapsed_ms = round((perf_counter() - started) * 1000, 2)
        execution = result.execution
        detail = {
            "input": question, "expected": expected, "status": result.status,
            "code": result.code, "message": result.message, "failure": score_turn(expected, result),
            "model_calls": result.model_calls, "corrections": result.corrections,
            "model_stages": result.model_stages, "schema_expansions": result.schema_expansions,
            "usage": [usage.model_dump(exclude_none=True) for usage in result.usage],
            "elapsed_ms": elapsed_ms, "stage_ms": dict(result.stage_ms),
        }
        if execution is not None:
            detail.update(
                columns=execution.columns,
                rows=[[encode_cell(cell) for cell in row] for row in execution.rows],
                sql=execution.payload.sql,
                mysql_ms=round(execution.elapsed_ms, 2),
            )
        turns.append(detail)
        previous_status = result.status
    return {"id": case["id"], "category": case["category"], "passed": all(t["failure"] is None for t in turns), "turns": turns}


def check_fixture(reader, key):
    with reader_engine(reader).connect() as connection:
        dialect = connection.dialect
        for table, expected in key["fixture_counts"].items():
            identifier = dialect.identifier_preparer.quote_identifier(table)
            actual = connection.exec_driver_sql(f"SELECT COUNT(*) FROM {identifier}").scalar_one()
            if actual != expected:
                raise ValueError(f"Fixture changed: {table} contains {actual} rows; expected {expected}.")
        return connection.exec_driver_sql("SELECT VERSION()").scalar_one()


def checkpoint(path, report):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pending.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    reader = ReaderSettings.from_env()
    app = AppSettings.from_env()
    if app.llm_provider != "ollama":
        parser.error("The live benchmark requires LLM_PROVIDER=ollama.")
    manifest = json.loads((BENCHMARKS / "cases.json").read_text(encoding="utf-8"))
    name = reader.database.lower()
    key = json.loads((BENCHMARKS / "expected" / f"{name}.json").read_text(encoding="utf-8"))
    cases = [case for case in manifest["cases"] if case["database"] == name]
    if not cases or set(key["answers"]) != {case["id"] for case in cases}:
        parser.error("The answer key does not cover the selected database.")
    if args.output.exists():
        parser.error("Use a new output path to preserve the previous run.")
    mysql_version = check_fixture(reader, key)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "database": name, "mysql_version": mysql_version, "model": app.llm_model,
        "max_result_rows": app.max_result_rows, "llm_timeout_seconds": app.llm_timeout_seconds,
        "schema_small_max_tables": app.schema_small_max_tables,
        "schema_small_max_columns": app.schema_small_max_columns,
        "schema_max_expansions": app.schema_max_expansions,
        "schema_catalog_page_bytes": app.schema_catalog_page_bytes,
        "started_at": datetime.now(UTC).isoformat(), "planned_cases": len(cases),
        "complete": False, "summary": {}, "cases": [],
    }
    checkpoint(args.output, report)
    for case in cases:
        pipeline = create_query_pipeline(app, reader)
        outcome = evaluate_case(pipeline, case, key["answers"][case["id"]])
        report["cases"].append(outcome)
        counts = report["summary"].setdefault(case["category"], {"passed": 0, "failed": 0})
        counts["passed" if outcome["passed"] else "failed"] += 1
        checkpoint(args.output, report)
        reason = next((turn["failure"] for turn in outcome["turns"] if turn["failure"]), "pass")
        print(f"{len(report['cases'])}/{len(cases)} {case['id']}: {reason}", flush=True)
    report["complete"] = True
    report["finished_at"] = datetime.now(UTC).isoformat()
    checkpoint(args.output, report)


if __name__ == "__main__":
    main()
