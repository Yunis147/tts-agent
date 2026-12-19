"""Resume the saved 12-case Sakila comparison from a local terminal."""

import argparse
from collections import Counter
from datetime import UTC, datetime
import json
import os
from time import monotonic, sleep
from unittest.mock import patch

import httpx

from benchmarks.evaluate import BENCHMARKS, check_fixture, checkpoint, evaluate_case
from server.config.settings import AppSettings, ReaderSettings
from server.core.query_pipeline import create_query_pipeline


ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
MODEL = "openai/gpt-oss-120b"
REPORT_PATH = BENCHMARKS / "runs" / "sakila-groq-gpt-oss-120b-balanced-twelve.json"
UNSCORED = {"authentication", "model_not_found", "quota_exceeded", "timeout", "unavailable"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def show_progress(report, cases):
    planned = Counter(cases[case_id]["category"] for case_id in report["selected_ids"])
    scored = Counter(case["category"] for case in report["cases"])
    passed = Counter(case["category"] for case in report["cases"] if case["passed"])
    print("\nCategory          Passed  Failed  Pending")
    for category, total in planned.items():
        print(f"{category:<17} {passed[category]:>6}  {scored[category]-passed[category]:>6}  {total-scored[category]:>7}")
    print(f"\nTotal passed: {sum(passed.values())}/{sum(planned.values())}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--status", action="store_true", help="Read the checkpoint without making API calls.")
    args = parser.parse_args()
    report = read_json(REPORT_PATH)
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
    if reader.database.casefold() != "sakila" or report["database"] != "sakila" or report["model"] != MODEL:
        parser.error("This checkpoint requires the Sakila reader and GPT-OSS 120B.")
    key = read_json(BENCHMARKS / "expected" / "sakila.json")
    if check_fixture(reader, key) != report["mysql_version"]:
        parser.error("The MySQL version differs from the saved run.")

    send = httpx.Client.send
    last_request = monotonic() - 17
    attempts = []

    def groq_only(client, request, **kwargs):
        nonlocal last_request
        if request.method != "POST" or str(request.url) != ENDPOINT:
            raise RuntimeError("Unexpected HTTP destination for the Groq benchmark.")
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

    completed = {case["id"] for case in report["cases"]}
    for case_id in report["selected_ids"]:
        if case_id in completed:
            continue
        attempts.clear()
        with patch.object(httpx.Client, "send", groq_only):
            result = evaluate_case(create_query_pipeline(app, reader), cases[case_id], key["answers"][case_id])
        result["groq_http_statuses"] = attempts.copy()
        if any(turn.get("code") in UNSCORED for turn in result["turns"]):
            report.setdefault("unscored_attempts", []).append(result)
            checkpoint(REPORT_PATH, report)
            print(f"{case_id} was left pending after a Groq availability, quota, or connection issue.", flush=True)
            break
        report["cases"].append(result)
        checkpoint(REPORT_PATH, report)
        failure = next((turn["failure"] for turn in result["turns"] if turn["failure"]), None)
        print(f"{len(report['cases'])}/{len(report['selected_ids'])} {case_id} {failure or 'PASS'}", flush=True)
    report["complete"] = len(report["cases"]) == len(report["selected_ids"])
    report["updated_at"] = datetime.now(UTC).isoformat()
    checkpoint(REPORT_PATH, report)
    show_progress(report, cases)


if __name__ == "__main__":
    main()
