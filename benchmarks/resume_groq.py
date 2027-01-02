"""Run or resume a scored MySQL benchmark with Groq."""

import argparse
from collections import Counter
from datetime import UTC, datetime
import json
import os
from statistics import median
from time import monotonic, sleep
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from benchmarks.evaluate import BENCHMARKS, check_fixture, checkpoint, encode_cell, evaluate_case
from server.config.settings import AppSettings, ReaderSettings
from server.core import query_pipeline
from server.llm import groq


ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
MODEL = "openai/gpt-oss-120b"
RUNS = BENCHMARKS / "runs"
GROQ_RUNS = RUNS / "groq"
OLLAMA_BASELINE_PATH = RUNS / "ollama" / "sakila-baseline.json"
REPORT_PATH = GROQ_RUNS / "sakila-groq-gpt-oss-120b-balanced-twelve.json"
FIVE_PATH = GROQ_RUNS / "sakila-groq-gpt-oss-120b-five.json"
REMAINING_PATH = GROQ_RUNS / "sakila-groq-gpt-oss-120b-remaining-failures.json"
OLLAMA_PASSES_PATH = GROQ_RUNS / "sakila-groq-gpt-oss-120b-ollama-passes.json"
GROQ_FAILURES_PATH = GROQ_RUNS / "sakila-groq-gpt-oss-120b-failed-retry.json"
COMBINED_PATH = GROQ_RUNS / "sakila-groq-gpt-oss-120b.json"
SCHEMA_REGRESSION_PATH = GROQ_RUNS / "rechecks" / "sakila-schema-regression.json"
SAKILA_FULL_PATH = GROQ_RUNS / "rechecks" / "sakila-full.json"
EMPLOYEES_PATH = GROQ_RUNS / "employees-groq-gpt-oss-120b.json"
EMPLOYEES_FAILURES_PATH = GROQ_RUNS / "employees-groq-gpt-oss-120b-failed-retry.json"
EMPLOYEES_SCHEMA_PATH = GROQ_RUNS / "rechecks" / "employees-schema-regression.json"
SCHEMA_REGRESSION_IDS = ("SAK-035", "SAK-042", "SAK-046")
UNSCORED = {"authentication", "model_not_found", "quota_exceeded", "timeout", "unavailable"}


def read_json(path):
    if path in {EMPLOYEES_PATH, EMPLOYEES_FAILURES_PATH, EMPLOYEES_SCHEMA_PATH} and EMPLOYEES_PATH.exists():
        employees = json.loads(EMPLOYEES_PATH.read_text(encoding="utf-8"))
        if "source_runs" in employees:
            return restore_run(employees, path)
        if path == EMPLOYEES_PATH:
            return employees
    if path.exists() or path.parent != GROQ_RUNS or path == COMBINED_PATH or not COMBINED_PATH.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    combined = json.loads(COMBINED_PATH.read_text(encoding="utf-8"))
    return restore_run(combined, path)


def restore_run(combined, path):
    source = combined["source_runs"].get(path.name)
    if source is None:
        raise FileNotFoundError(path)
    results = {
        case["id"]: entry["result"]
        for case in combined["cases"]
        for entry in case["history"]
        if entry["source_run"] == path.name
    }
    return {**source["metadata"], "cases": [results[case_id] for case_id in source["case_ids"]]}


def remaining_report():
    baseline_path = OLLAMA_BASELINE_PATH
    previous_paths = (FIVE_PATH, REPORT_PATH)
    baseline = read_json(baseline_path)
    previous = [read_json(path) for path in previous_paths]
    if not baseline["complete"] or baseline["database"] != "sakila" or any(
        not run["complete"] or run["database"] != "sakila" or run["model"] != MODEL for run in previous
    ):
        raise ValueError("A completed Sakila baseline and both completed GPT-OSS 120B runs are required.")
    tested = {case["id"] for run in previous for case in run["cases"]}
    failed = [case["id"] for case in baseline["cases"] if not case["passed"]]
    selected = [case_id for case_id in failed if case_id not in tested]
    return {
        "schema_version": 1,
        "database": "sakila",
        "model": MODEL,
        "mysql_version": baseline["mysql_version"],
        "ollama_baseline": baseline_path.relative_to(RUNS).as_posix(),
        "excluded_runs": [path.relative_to(RUNS).as_posix() for path in previous_paths],
        "excluded_failed_ids": [case_id for case_id in failed if case_id in tested],
        "selected_ids": selected,
        "complete": not selected,
        "cases": [],
    }


def ollama_passes_report():
    baseline_path = OLLAMA_BASELINE_PATH
    baseline = read_json(baseline_path)
    balanced = read_json(REPORT_PATH)
    if (
        not baseline["complete"] or baseline["database"] != "sakila"
        or not balanced["complete"] or balanced["database"] != "sakila" or balanced["model"] != MODEL
        or balanced["mysql_version"] != baseline["mysql_version"]
    ):
        raise ValueError("The completed Sakila baseline and balanced Groq run must use the same MySQL version.")
    selected = [case["id"] for case in baseline["cases"] if case["passed"]]
    reused = [
        dict(case, reused_from=REPORT_PATH.relative_to(RUNS).as_posix())
        for case in balanced["cases"] if case["id"] in selected
    ]
    return {
        "schema_version": 1,
        "database": "sakila",
        "model": MODEL,
        "mysql_version": baseline["mysql_version"],
        "ollama_baseline": baseline_path.relative_to(RUNS).as_posix(),
        "selected_ids": selected,
        "complete": len(reused) == len(selected),
        "cases": reused,
    }


def groq_failures_report():
    source_paths = (FIVE_PATH, REPORT_PATH, REMAINING_PATH, OLLAMA_PASSES_PATH)
    source_runs = [read_json(path) for path in source_paths]
    mysql_version = source_runs[0]["mysql_version"]
    failed: dict[str, list[str]] = {}
    for path, run in zip(source_paths, source_runs, strict=True):
        if (
            not run["complete"] or run["database"] != "sakila"
            or run["model"] != MODEL or run["mysql_version"] != mysql_version
        ):
            raise ValueError("All four source reports must be complete Sakila GPT-OSS 120B runs on the same MySQL version.")
        for case in run["cases"]:
            if not case["passed"]:
                failed.setdefault(case["id"], []).append(path.relative_to(RUNS).as_posix())
    return {
        "schema_version": 1,
        "database": "sakila",
        "model": MODEL,
        "mysql_version": mysql_version,
        "source_runs": [path.relative_to(RUNS).as_posix() for path in source_paths],
        "previous_failures": failed,
        "selected_ids": sorted(failed),
        "complete": not failed,
        "cases": [],
    }


def post_change_report(selected_ids=None):
    baseline = read_json(COMBINED_PATH)
    ids = list(selected_ids) if selected_ids is not None else [case["id"] for case in baseline["cases"]]
    first_attempts = [
        next(entry["result"] for entry in case["history"] if "reused_from" not in entry["result"])
        for case in baseline["cases"] if case["id"] in ids
    ]
    return {
        "schema_version": 1,
        "database": baseline["database"],
        "model": baseline["model"],
        "mysql_version": baseline["mysql_version"],
        "comparison_baseline": COMBINED_PATH.relative_to(RUNS).as_posix(),
        "selected_ids": ids,
        "baseline_first_passes": sum(case["passed"] for case in first_attempts),
        "baseline_performance": performance_summary(first_attempts),
        "complete": False,
        "cases": [],
    }


def employees_report():
    key = read_json(BENCHMARKS / "expected" / "employees.json")
    return {
        "schema_version": 1,
        "database": "employees",
        "model": MODEL,
        "mysql_version": key["mysql_version"],
        "selected_ids": list(key["answers"]),
        "complete": False,
        "cases": [],
    }


def employees_failures_report():
    report = employees_report()
    baseline = read_json(EMPLOYEES_PATH)
    results = {case["id"]: case for case in baseline["cases"]}
    if (
        not baseline["complete"]
        or any(baseline[field] != report[field] for field in ("database", "model", "mysql_version"))
        or set(results) != set(report["selected_ids"])
        or len(results) != len(baseline["cases"])
    ):
        raise ValueError("A completed Employees GPT-OSS 120B baseline covering every case is required.")
    selected = [case_id for case_id in report["selected_ids"] if not results[case_id]["passed"]]
    return {
        **report,
        "source_run": EMPLOYEES_PATH.relative_to(RUNS).as_posix(),
        "selected_ids": selected,
        "complete": not selected,
    }


def performance_summary(cases):
    turns = [turn for case in cases for turn in case["turns"] if "elapsed_ms" in turn]
    case_ms = [sum(turn.get("elapsed_ms", 0) for turn in case["turns"]) for case in cases]
    tokens = [usage["total_tokens"] for turn in turns for usage in turn.get("usage", []) if "total_tokens" in usage]
    stages: dict[str, list[float]] = {}
    for turn in turns:
        for stage, elapsed in turn.get("stage_ms", {}).items():
            stages.setdefault(stage, []).append(elapsed)
    model_calls = sum(turn["model_calls"] for turn in turns)
    return {
        "median_case_ms": round(median(case_ms), 2) if case_ms else None,
        "reported_tokens": sum(tokens),
        "tokens_per_case": round(sum(tokens) / len(cases), 2) if cases and len(tokens) == model_calls else None,
        "calls_reporting_tokens": len(tokens),
        "model_calls": model_calls,
        "median_stage_ms_when_reached": {stage: round(median(values), 2) for stage, values in stages.items()},
    }


def show_progress(report, cases):
    planned = Counter(cases[case_id]["category"] for case_id in report["selected_ids"])
    scored = Counter(case["category"] for case in report["cases"])
    passed = Counter(case["category"] for case in report["cases"] if case["passed"])
    print("\nCategory          Passed  Failed  Pending")
    for category, total in planned.items():
        print(f"{category:<17} {passed[category]:>6}  {scored[category]-passed[category]:>6}  {total-scored[category]:>7}")
    print(f"\nTotal passed: {sum(passed.values())}/{sum(planned.values())}")
    if report.get("performance"):
        print("Timing and token summary:", json.dumps(report["performance"]))
    if "baseline_performance" in report:
        print(f"Baseline first passes: {report['baseline_first_passes']}/{len(report['selected_ids'])}")
        print("Baseline timing and token summary:", json.dumps(report["baseline_performance"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", action="store_true", help="Read the checkpoint without making API calls.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--remaining-failures", action="store_true", help="Score Ollama failures absent from both prior Groq runs.")
    mode.add_argument("--ollama-passes", action="store_true", help="Score cases Ollama passed, reusing an existing Groq score when available.")
    mode.add_argument("--groq-failures", action="store_true", help="Rerun only scored failures from the four original Groq reports.")
    mode.add_argument("--schema-regression", action="store_true", help="Check the two schema regressions and the nonexistent-field control.")
    mode.add_argument("--sakila-full", action="store_true", help="Run all 46 Sakila cases against the current implementation.")
    mode.add_argument("--employees", action="store_true", help="Run or resume all 39 Employees cases.")
    mode.add_argument("--employees-failures", action="store_true", help="Retry only failed cases from the completed Employees run.")
    mode.add_argument("--employees-schema-regression", action="store_true",
                      help="Recheck the original Employees failures after adaptive schema selection.")
    args = parser.parse_args()
    database = "employees" if args.employees or args.employees_failures or args.employees_schema_regression else "sakila"
    report_path = REPORT_PATH
    if args.remaining_failures:
        report_path = REMAINING_PATH
    elif args.ollama_passes:
        report_path = OLLAMA_PASSES_PATH
    elif args.groq_failures:
        report_path = GROQ_FAILURES_PATH
    elif args.schema_regression:
        report_path = SCHEMA_REGRESSION_PATH
    elif args.sakila_full:
        report_path = SAKILA_FULL_PATH
    elif args.employees:
        report_path = EMPLOYEES_PATH
    elif args.employees_failures:
        report_path = EMPLOYEES_FAILURES_PATH
    elif args.employees_schema_regression:
        report_path = EMPLOYEES_SCHEMA_PATH
    try:
        report = read_json(report_path)
    except FileNotFoundError:
        initializers = {
            REMAINING_PATH: remaining_report,
            OLLAMA_PASSES_PATH: ollama_passes_report,
            GROQ_FAILURES_PATH: groq_failures_report,
            SCHEMA_REGRESSION_PATH: lambda: post_change_report(SCHEMA_REGRESSION_IDS),
            SAKILA_FULL_PATH: post_change_report,
            EMPLOYEES_PATH: employees_report,
            EMPLOYEES_FAILURES_PATH: employees_failures_report,
            EMPLOYEES_SCHEMA_PATH: employees_failures_report,
        }
        if report_path not in initializers:
            raise
        report = initializers[report_path]()
    cases = {case["id"]: case for case in read_json(BENCHMARKS / "cases.json")["cases"]}
    if args.status or report["complete"]:
        show_progress(report, cases)
        return
    if os.environ.get("POWERSHELL_TELEMETRY_OPTOUT", "").lower() not in {"1", "yes", "true"}:
        parser.error("Run this in the local terminal that started with POWERSHELL_TELEMETRY_OPTOUT=1.")

    # Set only this process's provider. Use the configured HTTPS proxy when present.
    os.environ.update(LLM_PROVIDER="groq", LLM_MODEL=MODEL)
    if os.environ.get("HTTPS_PROXY") and os.environ.get("ALL_PROXY", "").startswith(("socks5:", "socks5h:")):
        os.environ.pop("ALL_PROXY")
    app, reader = AppSettings.from_env(), ReaderSettings.from_env()
    if database == "employees":
        reader = reader.model_copy(update={"database": database})
    if reader.database.casefold() != database or report["database"] != database or report["model"] != MODEL:
        parser.error(f"This checkpoint requires the {database} reader and GPT-OSS 120B.")
    key = read_json(BENCHMARKS / "expected" / f"{database}.json")
    if any(case_id not in key["answers"] or cases.get(case_id, {}).get("database") != database
           for case_id in report["selected_ids"]):
        parser.error("The selected cases must belong to the requested database and have answer keys.")
    if check_fixture(reader, key) != report["mysql_version"]:
        parser.error("The MySQL version differs from the saved run.")

    send = httpx.Client.send
    parse = groq.parse_response
    compile_query = query_pipeline.compile_query
    last_request = monotonic() - 17
    attempts = []
    trace = []

    def record_intent(content, response_type, **kwargs):
        try:
            intent = parse(content, response_type, **kwargs)
        except groq.ProviderError:
            event = {"stage": "plan_validation"}
            if isinstance(content, str):
                try:
                    response_type.model_validate_json(content)
                except ValidationError as error:
                    event["issues"] = error.errors(include_input=False, include_context=False, include_url=False)
            trace.append(event)
            raise
        trace.append({"stage": "groq_intent", "intent": intent.model_dump(mode="json", exclude_defaults=True)})
        return intent

    def record_compile(*args, **kwargs):
        try:
            payload = compile_query(*args, **kwargs)
        except query_pipeline.QueryBuildError as error:
            trace.append({"stage": "sql_compile", "issue": str(error)})
            raise
        trace.append({
            "stage": "sql_compile", "sql": payload.sql,
            "bindings": [encode_cell(value) for value in payload.parameters],
        })
        return payload

    def groq_only(client, request, **kwargs):
        nonlocal last_request
        if request.method != "POST" or str(request.url) != ENDPOINT:
            raise RuntimeError("Unexpected HTTP destination for the Groq benchmark.")
        if args.employees_schema_regression:
            payload = json.loads(request.content)
            user_message = json.loads(payload["messages"][1]["content"])
            if "catalog" in user_message:
                schema = user_message["catalog"]
                stage = "selection_catalog"
            else:
                schema = json.loads(user_message["schema_context"])["schema"]
                stage = "planner_schema"
            trace.append({"stage": stage, "tables": [table["name"] for table in schema["tables"]]})
        for attempt in range(3):
            sleep(max(0, 17 - (monotonic() - last_request)))
            last_request = monotonic()
            response = send(client, request, **kwargs)
            attempts.append(response.status_code)
            if response.status_code != 429 or attempt == 2:
                return response
            retry_after = response.headers.get("retry-after", "")
            delay = int(retry_after) + 1 if retry_after.isdigit() else 61
            if delay > 90:
                return response
            response.close()
            print(f"Groq rate limit. Retrying in {delay} seconds.", flush=True)

    if args.employees_schema_regression:
        fields = {
            "schema_small_max_tables", "schema_small_max_columns", "schema_catalog_page_bytes",
            "schema_max_expansions", "max_llm_calls_per_turn", "select_timeout_ms", "max_result_rows",
        }
        settings = app.model_dump(include=fields)
        if report.setdefault("settings", settings) != settings:
            parser.error("Restore the original benchmark settings to resume this checkpoint.")
    report.setdefault("started_at", datetime.now(UTC).isoformat())
    report_path.parent.mkdir(parents=True, exist_ok=True)
    checkpoint(report_path, report)
    completed = {case["id"] for case in report["cases"]}
    for case_id in report["selected_ids"]:
        if case_id in completed:
            continue
        attempts.clear()
        trace.clear()
        with patch.object(httpx.Client, "send", groq_only), patch.object(groq, "parse_response", record_intent), patch.object(
            query_pipeline, "compile_query", record_compile,
        ):
            pipeline = query_pipeline.create_query_pipeline(app, reader)
            result = evaluate_case(pipeline, cases[case_id], key["answers"][case_id])
        result["groq_http_statuses"] = attempts.copy()
        result["trace"] = trace.copy()
        if any(turn.get("code") in UNSCORED for turn in result["turns"]):
            report.setdefault("unscored_attempts", []).append(result)
            checkpoint(report_path, report)
            print(f"{case_id} was left pending after a Groq availability, quota, or connection issue.", flush=True)
            break
        report["cases"].append(result)
        if database == "employees" or "comparison_baseline" in report:
            report["performance"] = performance_summary(report["cases"])
        checkpoint(report_path, report)
        failure = next((turn["failure"] for turn in result["turns"] if turn["failure"]), None)
        print(f"{len(report['cases'])}/{len(report['selected_ids'])} {case_id} {failure or 'PASS'}", flush=True)
    report["complete"] = len(report["cases"]) == len(report["selected_ids"])
    report["updated_at"] = datetime.now(UTC).isoformat()
    checkpoint(report_path, report)
    show_progress(report, cases)


if __name__ == "__main__":
    main()
