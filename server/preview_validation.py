"""Print Phase E decisions for three fixed inputs without executing any query."""

from dataclasses import replace

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from server.config.settings import AppSettings, ReaderSettings
from server.core.query_builder import QueryBuildError, compile_query
from server.core.query_validation import validate_query
from server.database.discovery import discover_schema
from server.models.intent import QueryPlan


def main() -> int:
    try:
        settings = AppSettings.from_env()
        schema = discover_schema(ReaderSettings.from_env())
        plan = QueryPlan.model_validate_json('''{
            "operation":"select", "entities":{"base":"customers"},
            "projections":["customers.name"],
            "filters":[{"field":"customers.city", "op":"eq", "value":"Pune"}]
        }''')
        original = compile_query(plan, schema, max_rows=settings.max_result_rows)
    except (ValidationError, QueryBuildError, SQLAlchemyError) as error:
        print(f"Could not prepare the SQL validation preview ({type(error).__name__}). Check settings and the retail schema.")
        return 1

    examples = (
        ("Compiled query matches the plan", original, "approved"),
        ("Filter value changed", replace(original, parameters=("Hyderabad", *original.parameters[1:])), "bindings_mismatch"),
        ("Locking clause added", replace(original, sql=original.sql + " FOR UPDATE"), "unsupported_syntax"),
    )
    print("Phase E SQL validation preview")
    print("Question: Which customers are in Pune?")
    print(f"Resolved plan: {plan.model_dump_json(exclude_defaults=True, exclude_none=True)}")
    for name, payload, expected in examples:
        report = validate_query(payload, plan, schema, max_rows=settings.max_result_rows)
        print(f"\nCase: {name}")
        print(payload.sql)
        print(f"Bound values: {payload.parameters}")
        print(f"Decision: {report.status.upper()}")
        for issue in report.issues:
            print(f"{issue.stage} [{issue.code}]: {issue.message}")
        observed = report.issues[0].code if report.issues else report.status
        if observed != expected:
            print("Preview check failed.")
            return 1
    print("\nAll three preview checks passed. No query was executed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
