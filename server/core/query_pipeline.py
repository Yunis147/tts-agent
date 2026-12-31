"""Connect intent, validation, correction, and the read-only query executor."""

from dataclasses import dataclass
from functools import partial
from typing import Literal, Protocol

from mysql.connector import Error
from sqlalchemy.exc import SQLAlchemyError

from server.config.settings import AppSettings, ReaderSettings
from server.core.ambiguity import unresolved_intent
from server.core.correction_policy import preserves_intent
from server.core.intent_session import IntentSession, render_intent_context
from server.core.query_builder import CompiledQuery, QueryBuildError, compile_query
from server.core.query_validation import ValidationResult, approved_payload, validate_query
from server.core.schema_context import SchemaCache
from server.core.timing import StageTimings, ModelBudget, SchemaRecoveryError
from server.database.discovery import discover_schema
from server.database.execution_errors import QueryExecutionError, classify_mysql_error
from server.database.executor import ExecutionResult, ReadOnlyExecutor
from server.llm.factory import create_provider
from server.llm.provider import IntentProvider, ProviderError, SQLReviewer
from server.models.provider import TokenUsage


class QueryExecutor(Protocol):
    def execute(self, validation: ValidationResult) -> ExecutionResult: ...


@dataclass(frozen=True, slots=True)
class PipelineEvent:
    action: Literal["correct", "execute"]
    detail: str


@dataclass(frozen=True, slots=True)
class PipelineResult:
    status: Literal["success", "clarification", "rejected", "failed"]
    code: str
    message: str
    model_calls: int = 0
    corrections: int = 0
    events: tuple[PipelineEvent, ...] = ()
    execution: ExecutionResult | None = None
    usage: tuple[TokenUsage, ...] = ()
    stage_ms: tuple[tuple[str, float], ...] = ()
    model_stages: tuple[str, ...] = ()
    schema_expansions: int = 0


def decide_validation(report: ValidationResult) -> Literal["execute", "correct", "clarify", "reject", "fail"]:
    if any(issue.stage == "security" for issue in report.issues):
        return "reject"
    if approved_payload(report) is not None:
        return "execute"
    if report.status == "rejected" and report.issues:
        return "correct"
    if any(issue.code in {"review_uncertain", "review_question"} for issue in report.issues):
        return "clarify"
    return "fail"


class QueryPipeline:
    def __init__(
        self, provider: IntentProvider, schema: SchemaCache, executor: QueryExecutor, *,
        settings: AppSettings, reviewer: SQLReviewer | None = None,
    ) -> None:
        self._provider = provider
        self._schema = schema
        self._executor = executor
        self._settings = settings
        self._reviewer = reviewer
        self._intents = IntentSession(provider, schema, settings=settings, max_clarification_turns=settings.max_clarification_turns)

    def cancel_pending(self) -> None:
        self._intents.cancel_pending()

    @property
    def awaiting_clarification(self) -> bool:
        return self._intents.awaiting_clarification

    def submit(self, question: str, *, follow_up: bool = False) -> PipelineResult:
        calls = 0
        corrections = 0
        events: list[PipelineEvent] = []
        usage: list[TokenUsage] = []
        timings = StageTimings()

        def finish(status, code, message, execution=None) -> PipelineResult:
            return PipelineResult(
                status, code, message, calls, corrections, tuple(events), execution, tuple(usage), timings.snapshot(),
                tuple(budget.stages), budget.expansions,
            )

        def schema_failure(error: SQLAlchemyError) -> PipelineResult:
            original = getattr(error, "orig", None)
            if isinstance(original, Error):
                failure = classify_mysql_error(original, statement_started=False)
                return finish("rejected" if failure.category == "policy" else "failed", failure.code, failure.message)
            return finish("failed", "schema_unavailable", "MySQL schema discovery failed.")

        budget = ModelBudget(self._settings.max_llm_calls_per_turn, timings, usage)
        try:
            turn = self._intents.submit(question, follow_up=follow_up, remember=False, timings=timings, budget=budget)
        except ProviderError as error:
            calls = len(usage)
            return finish("failed", error.failure.code, str(error))
        except SQLAlchemyError as error:
            return schema_failure(error)
        except SchemaRecoveryError as error:
            calls = len(usage)
            return finish("failed", error.code, str(error))
        calls = len(usage)
        if turn.intent.status != "plan":
            status = "clarification" if turn.intent.status == "clarification" else "rejected"
            return finish(status, turn.intent.status, turn.intent.message)

        authoritative = turn.authoritative
        original = candidate = turn.intent.plan
        request, snapshot, anchor = turn.request, turn.schema, turn.date_anchor
        assert candidate is not None and request is not None and snapshot is not None and anchor is not None
        resolved_text = " ".join((request.question, *(answer.answer for answer in request.clarifications)))
        if request.follow_up is not None:
            previous = request.follow_up
            previous_text = " ".join((previous.question, *(answer.answer for answer in previous.clarifications)))
            resolved_text = f"Previous question: {previous_text}\nFollow-up: {resolved_text}"
        seen_plans = set()
        seen_payloads: set[CompiledQuery] = set()

        while True:
            if candidate in seen_plans:
                return finish("failed", "repeated_candidate", "Correction returned a plan already tried.")
            seen_plans.add(candidate)
            refresh_schema = False
            try:
                with timings.measure("sql_compilation"):
                    payload = compile_query(candidate, snapshot, max_rows=self._settings.max_result_rows)
            except QueryBuildError as error:
                reason = str(error)
            else:
                if payload in seen_payloads:
                    return finish("failed", "repeated_candidate", "Correction produced SQL and bindings already tried.")
                seen_payloads.add(payload)
                with timings.measure("sql_validation"):
                    report = validate_query(
                        payload, candidate, snapshot, max_rows=self._settings.max_result_rows,
                        reviewer=self._reviewer, question=resolved_text,
                        available_review_calls=self._settings.max_llm_calls_per_turn - calls,
                    )
                calls += report.review_calls
                if report.review_calls:
                    usage.append(report.review_usage)
                    budget.stages.append("review")
                decision = decide_validation(report)
                if decision == "execute":
                    try:
                        with timings.measure("mysql_execution"):
                            result = self._executor.execute(report)
                    except QueryExecutionError as error:
                        failure = error.failure
                        if failure.category != "recoverable":
                            status = "rejected" if failure.category == "policy" else "failed"
                            return finish(status, failure.code, failure.message)
                        reason = failure.message
                        refresh_schema = failure.refresh_schema
                    else:
                        self._intents.remember(request, candidate)
                        events.append(PipelineEvent("execute", "The validated query returned rows." if result.rows else "The validated query returned no rows."))
                        return finish("success", "rows" if result.rows else "empty", events[-1].detail, result)
                else:
                    issue = next((item for item in report.issues if item.stage == "security"), report.issues[0])
                    reason = issue.message
                    if decision == "clarify":
                        reply = self._intents.request_clarification(request, anchor, "What result should the query return? Please specify the filters or calculation.")
                        return finish("clarification" if reply.status == "clarification" else "rejected", reply.status, reply.message)
                    if decision != "correct":
                        return finish("rejected" if decision == "reject" else "failed", issue.code, reason)

            if calls >= self._settings.max_llm_calls_per_turn:
                return finish("failed", "model_budget", "The model-call budget for this turn was exhausted.")
            if corrections >= self._settings.max_corrections:
                return finish("failed", "correction_budget", "The correction limit was reached.")
            if refresh_schema:
                try:
                    with timings.measure("schema_retrieval"):
                        snapshot = self._schema.get(refresh=True)
                except SQLAlchemyError as error:
                    return schema_failure(error)
                authoritative = snapshot
                request = request.model_copy(update={
                    "schema_context": render_intent_context(snapshot, anchor, resolved_text),
                })

            correction = request.model_copy(update={"previous_plan": candidate, "correction_feedback": reason})
            corrections += 1
            events.append(PipelineEvent("correct", reason))
            try:
                reply, correction, snapshot = self._intents.generate(
                    correction, snapshot, authoritative, budget, stage="correction",
                )
            except (ProviderError, SchemaRecoveryError) as error:
                calls = len(usage)
                code = error.failure.code if isinstance(error, ProviderError) else error.code
                return finish("failed", code, str(error))
            calls = len(usage)
            request = request.model_copy(update={"schema_context": correction.schema_context})
            proposed = unresolved_intent(correction, reply.intent, anchor)
            if proposed.plan is None:
                if proposed.status == "clarification":
                    reply = self._intents.request_clarification(request, anchor, proposed.message)
                    return finish("clarification" if reply.status == "clarification" else "rejected", reply.status, reply.message)
                return finish("rejected", "correction_unsupported", proposed.message)
            if not snapshot.permits(proposed.plan) or not authoritative.permits(proposed.plan):
                return finish("rejected", "correction_schema", "The correction uses fields or relationships outside the authorized schema.")
            if not preserves_intent(original, proposed.plan, snapshot):
                return finish("rejected", "correction_intent", "The correction would change the resolved request.")
            candidate = proposed.plan


def create_query_pipeline(
    settings: AppSettings, reader: ReaderSettings, *, provider: IntentProvider | None = None,
    reviewer: SQLReviewer | None = None,
) -> QueryPipeline:
    return QueryPipeline(
        provider if provider is not None else create_provider(settings),
        SchemaCache(partial(discover_schema, reader)),
        ReadOnlyExecutor(reader, timeout_ms=settings.select_timeout_ms, max_rows=settings.max_result_rows),
        settings=settings, reviewer=reviewer,
    )
