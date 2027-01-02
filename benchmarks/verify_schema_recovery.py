"""Check adaptive schema selection with live Gemini and the Employees fixture."""

import argparse
import json

from pydantic import SecretStr, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from benchmarks.evaluate import BENCHMARKS, compare_rows, encode_cell
from server.config.settings import AppSettings, ReaderSettings
from server.core.calendar import utc_today
from server.core.intent_session import render_intent_context
from server.core.query_pipeline import create_query_pipeline
from server.core.schema_context import catalog_pages
from server.database.discovery import discover_schema
from server.llm.gemini import GeminiProvider
from server.llm.provider import ProviderError
from server.models.intent import IntentRequest
from server.models.provider import ProviderResult, TokenUsage
from server.models.schema_selection import SelectedTable, SelectionRequest, TableSelection


CASE_ID = "EMP-014"
ROUTES = ("small", "large", "recovery")
TARGETED = "targeted-recovery"


class ReportingGemini(GeminiProvider):
    def __init__(self, model: str, api_key: SecretStr, timeout_seconds: int, *, force_miss: bool) -> None:
        super().__init__(model=model, api_key=api_key, timeout_seconds=timeout_seconds)
        self.force_miss = force_miss
        self.requested_missing_table = False
        self.received_targeted_details = False

    def select_tables(self, request: SelectionRequest) -> tuple[TableSelection, TokenUsage]:
        if self.force_miss:
            selected = ()
            if any(table["name"] == "departments" for table in request.catalog["tables"]):
                print("  Agent 1 (scripted) supplies departments and omits dept_emp.", flush=True)
                selected = (SelectedTable(name="departments", columns=("dept_no",)),)
            return TableSelection(selected_tables=selected), TokenUsage()
        selection, usage = super().select_tables(request)
        print("  Agent 1 selected:", {item.name: item.columns for item in selection.selected_tables}, flush=True)
        return selection, usage

    def generate_intent(self, request: IntentRequest) -> ProviderResult:
        context = json.loads(request.schema_context)
        tables = [table["name"] for table in context["schema"]["tables"]]
        if self.requested_missing_table and "dept_emp" in tables and context.get("schema_is_partial"):
            self.received_targeted_details = True
        print(f"  Agent 2 sees: {', '.join(tables)}. Catalog supplied: {'catalog' in context}", flush=True)
        try:
            result = super().generate_intent(request)
        except ProviderError as error:
            print(f"  Agent 2 error: {error}", flush=True)
            raise
        intent = result.intent
        if intent.action == "get_table_schema" and "dept_emp" in intent.tables and "dept_emp" not in tables:
            self.requested_missing_table = True
        print("  Agent 2 returned:", intent.status, intent.action or "", *intent.tables, flush=True)
        return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route", choices=("all", *ROUTES, TARGETED), default="all")
    parser.add_argument("--model", default="gemini-3.5-flash-lite")
    args = parser.parse_args(argv)

    try:
        app = AppSettings.from_env()
        reader = ReaderSettings.from_env().model_copy(update={"database": "employees"})
    except ValidationError:
        parser.error("Check the app and MySQL reader settings in .env.")
    api_key = app.gemini_api_key
    if api_key is None:
        parser.error("Set GEMINI_API_KEY in .env or in your terminal environment.")
    app = app.model_copy(update={"llm_provider": "gemini", "llm_model": args.model})
    cases = json.loads((BENCHMARKS / "cases.json").read_text(encoding="utf-8"))["cases"]
    question = next(case["turns"][0]["input"] for case in cases if case["id"] == CASE_ID)
    key = json.loads((BENCHMARKS / "expected" / "employees.json").read_text(encoding="utf-8"))
    expected = key["answers"][CASE_ID][0]
    routes = ROUTES if args.route == "all" else (args.route,)
    print(f"{args.model} | employees | {CASE_ID}: {question}", flush=True)
    print(f"Expected MySQL rows: {expected['rows']}", flush=True)

    passed = 0
    for route in routes:
        print(f"\nChecking {route} route...", flush=True)
        settings = app.model_copy(update={
            "schema_small_max_tables": 20 if route == "small" else 1,
            "schema_small_max_columns": 200,
        })
        selection_pages = 1
        if route == TARGETED:
            try:
                snapshot = discover_schema(reader)
            except SQLAlchemyError:
                parser.error("Could not read the Employees schema using the MySQL reader settings.")
            full_bytes = len(render_intent_context(snapshot, utc_today(), question).encode("utf-8"))
            cap = full_bytes - 1
            selection_pages = len(catalog_pages(snapshot, cap))
            settings = settings.model_copy(update={
                "schema_catalog_page_bytes": cap,
                "max_llm_calls_per_turn": max(settings.max_llm_calls_per_turn, selection_pages + 5),
                "schema_max_expansions": max(settings.schema_max_expansions, 2),
            })
            print(f"  Full schema context: {full_bytes} bytes. Fallback limit: {cap} bytes.", flush=True)
        provider = ReportingGemini(
            args.model, api_key, settings.llm_timeout_seconds, force_miss=route in {"recovery", TARGETED},
        )
        result = create_query_pipeline(settings, reader, provider=provider).submit(question)
        stages = result.model_stages
        if result.execution is None:
            problem = f"{result.code}: {result.message}"
        else:
            rows = [[encode_cell(value) for value in row] for row in result.execution.rows]
            print(f"  MySQL rows: {rows}", flush=True)
            problem = compare_rows(expected["rows"], rows, ordered=expected["ordered"])
        if problem is None:
            if route == "small" and (not stages or set(stages) != {"intent"} or result.schema_expansions):
                problem = "Expected the full-schema planner route."
            elif route != "small" and stages[:selection_pages + 1] != ("selection",) * selection_pages + ("intent",):
                problem = "Expected schema selection followed by planning."
            elif route == "recovery" and ("recovery" not in stages or not result.schema_expansions):
                problem = "Expected the planner to recover the missing table."
            elif route == TARGETED and not provider.received_targeted_details:
                problem = "Expected Gemini to request dept_emp and receive its details without the full schema."
        print(f"  Stages: {' -> '.join(stages)} | Schema expansions: {result.schema_expansions}", flush=True)
        print(f"  {'PASS' if problem is None else 'FAIL - ' + problem}", flush=True)
        passed += problem is None

    print(f"\n{passed}/{len(routes)} checks passed.", flush=True)
    return int(passed != len(routes))


if __name__ == "__main__":
    raise SystemExit(main())
