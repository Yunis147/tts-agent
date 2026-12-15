"""Show three Phase F outcomes using fixed plans and the local MySQL reader."""

from pydantic import ValidationError

from server.config.settings import AppSettings, ReaderSettings
from server.core.query_pipeline import create_query_pipeline
from server.llm.mock import MockProvider
from server.models.intent import IntentResponse, QueryPlan


def main() -> int:
    try:
        settings = AppSettings.from_env()
        reader = ReaderSettings.from_env()
    except ValidationError as error:
        print(error)
        return 1

    count = QueryPlan.model_validate_json('''{
        "operation":"select", "entities":{"base":"customers"},
        "metrics":[{"alias":"customer_count","function":"count"}]
    }''')
    empty = QueryPlan.model_validate_json('''{
        "operation":"select", "entities":{"base":"customers"},
        "projections":["customers.id"], "filters":[{"field":"customers.id","op":"is_null"}]
    }''')
    incomplete = QueryPlan.model_validate_json('''{
        "operation":"select", "entities":{"base":"customers","related":["orders"]},
        "projections":["customers.id"], "joins":[{"type":"left","relationship":"customer_orders"}],
        "metrics":[{"alias":"order_count","function":"count","field":"orders.id"}],
        "order_by":[{"field":"customers.id","direction":"asc"}]
    }''')
    repaired = incomplete.model_copy(update={"group_by": ("customers.id",)})
    provider = MockProvider(IntentResponse(status="plan", plan=item) for item in (count, empty, incomplete, repaired))
    pipeline = create_query_pipeline(settings, reader, provider=provider)
    examples = (
        ("How many customers are there?", "rows", 0),
        ("List customers with no ID.", "empty", 0),
        ("How many orders does each customer have? Include customers without orders.", "rows", 1),
    )

    print("Phase F query execution preview (MySQL reader, scripted model)")
    for question, expected_code, expected_corrections in examples:
        print(f"\nQuestion: {question}")
        result = pipeline.submit(question)
        for event in result.events:
            print(f"{event.action}: {event.detail}")
        print(f"Status: {result.status} ({result.code})")
        print(f"Model calls: {result.model_calls} | Corrections: {result.corrections}")
        if result.execution is None:
            print(result.message)
        else:
            execution = result.execution
            print("Executed SQL:")
            print(execution.payload.sql)
            print(f"Bound values: {execution.payload.parameters}")
            print(" | ".join(execution.columns))
            for row in execution.rows:
                print(" | ".join("NULL" if value is None else str(value) for value in row))
            print(f"Returned rows: {len(execution.rows)} | MySQL time: {execution.elapsed_ms:.1f} ms")
            if execution.limit_reached:
                print("Row limit reached. Additional rows may exist.")
        if (result.code, result.corrections) != (expected_code, expected_corrections):
            print("Preview check failed.")
            return 1
    print("\nAll three execution checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
