"""Print the Phase D compilation output for two fixed retail questions."""

import json

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from server.config.settings import AppSettings, ReaderSettings
from server.core.query_builder import QueryBuildError, compile_query
from server.database.discovery import discover_schema
from server.models.intent import QueryPlan


def main() -> int:
    try:
        settings = AppSettings.from_env()
        schema = discover_schema(ReaderSettings.from_env())
    except ValidationError as error:
        print(error)
        return 1
    except SQLAlchemyError as error:
        print(f"Unable to read MySQL schema metadata ({type(error).__name__}). Check the reader account and server.")
        return 1

    examples = (
        ("How many customers are there?", '''{
            "operation":"select", "entities":{"base":"customers"},
            "metrics":[{"alias":"customer_count","function":"count"}]
        }'''),
        ("Which active customers spent more than 5,000 in November 2026?", '''{
            "operation":"select", "entities":{"base":"customers","related":["orders"]},
            "projections":["customers.id","customers.name"],
            "joins":[{"type":"inner","relationship":"customer_orders"}],
            "filters":[{"field":"customers.status","op":"eq","value":"active"}],
            "metrics":[{"alias":"total_spending","function":"sum","field":"orders.total_amount"}],
            "group_by":["customers.id","customers.name"],
            "having":[{"metric":"total_spending","op":"gt","value":5000}],
            "date_ranges":[{"field":"orders.order_date","start_inclusive":"2026-11-01","end_exclusive":"2026-12-01"}],
            "order_by":[{"metric":"total_spending","direction":"desc"}],
            "limit":10
        }'''),
    )

    print("Phase D SQL preview (compilation only)")
    for question, plan_json in examples:
        plan = QueryPlan.model_validate_json(plan_json)
        if plan.limit is not None and plan.limit > settings.max_result_rows:
            plan = plan.model_copy(update={"limit": settings.max_result_rows})
        print(f"\nQuestion: {question}")
        print("Input plan:")
        print(plan.model_dump_json(indent=2, exclude_none=True, exclude_defaults=True))
        try:
            payload = compile_query(plan, schema, max_rows=settings.max_result_rows)
        except QueryBuildError as error:
            print(f"Compilation failed: {error}")
            return 1
        print("Generated SQL:")
        print(payload.sql)
        print(f"Bound values, in placeholder order: {json.dumps(payload.parameters, default=str)}")
        print(f"Bound value types: {', '.join(type(value).__name__ for value in payload.parameters)}")
        print("Compilation passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
