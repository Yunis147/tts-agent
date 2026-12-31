"""Run deterministic checks before optional review and release the checked payload."""

from dataclasses import dataclass, field
import json
from typing import Literal

from server.core.query_builder import CompiledQuery, QueryBuildError, compile_query
from server.core.sql_policy import SQLPolicyError, check_sql_policy
from server.llm.provider import ProviderError, SQLReviewer
from server.models.intent import QueryPlan
from server.models.provider import TokenUsage
from server.models.review import ReviewRequest
from server.models.schema import SchemaSnapshot


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    stage: Literal["security", "semantics", "review"]
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class ValidationResult:
    status: Literal["approved", "rejected", "uncertain"]
    issues: tuple[ValidationIssue, ...] = ()
    approved_payload: CompiledQuery | None = None
    review_calls: int = 0
    review_usage: TokenUsage = TokenUsage()
    _checked: CompiledQuery | None = field(default=None, init=False, repr=False, compare=False)


def approved_payload(result: ValidationResult) -> CompiledQuery | None:
    if type(result) is ValidationResult and result.status == "approved" and result._checked is result.approved_payload:
        return result._checked
    return None


def _approval(payload: CompiledQuery, *, calls: int = 0, usage: TokenUsage = TokenUsage()) -> ValidationResult:
    result = ValidationResult("approved", approved_payload=payload, review_calls=calls, review_usage=usage)
    object.__setattr__(result, "_checked", payload)
    return result


_CLAUSES = {
    "expressions": "projections or metrics",
    "from_": "base table",
    "joins": "joins",
    "where": "filters or date ranges",
    "distinct": "DISTINCT",
    "group": "grouping",
    "having": "aggregate filters",
    "order": "ordering",
    "limit": "row limit",
}


def _review(
    reviewer: SQLReviewer, payload: CompiledQuery, plan: QueryPlan, question: str, available_calls: int
) -> ValidationResult:
    if available_calls <= 0:
        return ValidationResult("uncertain", (ValidationIssue(
            "review", "review_budget", "No model call remains for the requested semantic review.",
        ),))
    if not question.strip():
        return ValidationResult("uncertain", (ValidationIssue(
            "review", "review_question", "Semantic review needs the resolved user question.",
        ),))

    request = ReviewRequest(
        question=question, plan=plan, sql=payload.sql,
        bound_values_json=json.dumps(payload.parameters, default=str),
    )
    try:
        result = reviewer.review_query(request)
    except ProviderError as error:
        return ValidationResult("uncertain", (ValidationIssue(
            "review", "review_unavailable", f"Semantic review could not finish ({error.failure.code}).",
        ),), review_calls=1, review_usage=error.failure.usage)

    if result.advice.verdict == "correct":
        return _approval(payload, calls=1, usage=result.usage)
    if result.advice.verdict == "incorrect":
        return ValidationResult("rejected", (ValidationIssue(
            "review", "review_mismatch", "The semantic reviewer found a mismatch with the resolved question.",
        ),), review_calls=1, review_usage=result.usage)
    return ValidationResult("uncertain", (ValidationIssue(
        "review", "review_uncertain", "The semantic reviewer could not confirm that the query matches.",
    ),), review_calls=1, review_usage=result.usage)


def validate_query(
    payload: CompiledQuery,
    resolved_plan: QueryPlan,
    schema: SchemaSnapshot,
    *,
    max_rows: int = 100,
    reviewer: SQLReviewer | None = None,
    question: str = "",
    available_review_calls: int = 0,
) -> ValidationResult:
    """An approved result carries the original payload, without reserialization."""
    try:
        actual = check_sql_policy(payload, schema, max_rows=max_rows)
    except SQLPolicyError as error:
        return ValidationResult("rejected", (ValidationIssue("security", error.code, str(error)),))

    try:
        expected = compile_query(resolved_plan, schema, max_rows=max_rows)
        expected_ast = actual if expected.sql == payload.sql else check_sql_policy(expected, schema, max_rows=max_rows)
    except (QueryBuildError, SQLPolicyError):
        return ValidationResult("rejected", (ValidationIssue(
            "semantics", "uncompilable_intent", "The resolved plan cannot produce a policy-compliant query.",
        ),))

    issues = [
        ValidationIssue("semantics", f"{clause}_mismatch", f"SQL {description} differ from the resolved plan.")
        for clause, description in _CLAUSES.items() if actual.args.get(clause) != expected_ast.args.get(clause)
    ]
    if (
        payload.row_limit != expected.row_limit or len(payload.parameters) != len(expected.parameters)
        or any(type(given) is not type(wanted) or given != wanted
               for given, wanted in zip(payload.parameters, expected.parameters))
    ):
        issues.append(ValidationIssue("semantics", "bindings_mismatch", "Bound values or the row limit differ from the resolved plan."))
    if not issues and payload.sql != expected.sql:
        issues.append(ValidationIssue("semantics", "noncanonical_sql", "The SQL text differs from the controlled builder output."))
    if issues:
        return ValidationResult("rejected", tuple(issues))
    if reviewer is not None:
        return _review(reviewer, payload, resolved_plan, question, available_review_calls)
    return _approval(payload)
