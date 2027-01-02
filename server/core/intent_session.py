from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from functools import partial
import json

from server.config.settings import AppSettings, ReaderSettings
from server.core.ambiguity import known_ambiguity, unresolved_intent
from server.core.calendar import calendar_context, utc_today
from server.core.glossary import metric_fields, visible_terms
from server.core.schema_context import SchemaCache, is_small, reconstruct, expand_schema, catalog_pages
from server.llm.selection import selection_request
from server.core.timing import StageTimings, ModelBudget, SchemaRecoveryError
from server.database.discovery import discover_schema
from server.llm.factory import create_provider
from server.llm.provider import IntentProvider, ProviderError
from server.models.intent import Clarification, FollowUpContext, IntentRequest, IntentResponse, QueryPlan
from server.models.provider import ProviderName, TokenUsage
from server.models.schema_selection import TableSelection
from server.models.schema import SchemaSnapshot


@dataclass(frozen=True)
class IntentTurn:
    intent: IntentResponse
    provider: ProviderName | None = None
    model: str | None = None
    usage: TokenUsage = TokenUsage()
    request: IntentRequest | None = field(default=None, repr=False)
    schema: SchemaSnapshot | None = field(default=None, repr=False)
    date_anchor: date | None = None
    authoritative: SchemaSnapshot | None = None


def render_intent_context(schema: SchemaSnapshot, today: date, text: str) -> str:
    context = {
        "schema": asdict(schema),
        "business_terms": [asdict(term) for term in visible_terms(schema)],
        "calendar": calendar_context(today, text),
    }
    return json.dumps(context, separators=(",", ":"))


@dataclass(frozen=True)
class _PendingQuestion:
    question: str
    date_anchor: date
    clarifications: tuple[Clarification, ...] = ()
    asking: str | None = None
    follow_up: FollowUpContext | None = None


class IntentSession:
    """Preserve one resolved plan and the bounded details of the active question."""

    def __init__(
        self, provider: IntentProvider, schema: SchemaCache, *,
        settings: AppSettings | None = None, max_clarification_turns: int = 3, clock: Callable[[], date] = utc_today,
    ) -> None:
        if max_clarification_turns < 0:
            raise ValueError("Clarification budget cannot be negative")
        self.settings = settings or AppSettings()
        self._provider = provider
        self._schema = schema
        self._clock = clock
        self._max_clarifications = max_clarification_turns
        self._pending: _PendingQuestion | None = None
        self._resolved: FollowUpContext | None = None

    def cancel_pending(self) -> None:
        self._pending = None

    @property
    def awaiting_clarification(self) -> bool:
        return self._pending is not None

    def remember(self, request: IntentRequest, plan: QueryPlan) -> None:
        self._resolved = FollowUpContext(question=request.question, clarifications=request.clarifications, plan=plan)

    def request_clarification(self, request: IntentRequest, anchor: date, message: str) -> IntentResponse:
        pending = _PendingQuestion(request.question, anchor, request.clarifications, follow_up=request.follow_up)
        return self._accept(pending, IntentTurn(IntentResponse(status="clarification", message=message))).intent

    def submit(
        self, text: str, *, follow_up: bool = False, remember: bool = True, timings: StageTimings | None = None, budget: ModelBudget | None = None,
    ) -> IntentTurn:
        if timings is None:
            timings = StageTimings()
        if budget is None:
            budget = ModelBudget(self.settings.max_llm_calls_per_turn, timings, [])
        text = text.strip()
        if not text:
            raise ValueError("Enter a question or an answer")

        if self._pending is not None:
            pending = self._pending
            assert pending.asking is not None
            turn = replace(
                pending,
                clarifications=(*pending.clarifications, Clarification(question=pending.asking, answer=text)),
            )
        else:
            if follow_up and self._resolved is None:
                raise ValueError("Start with a question before asking a follow-up")
            turn = _PendingQuestion(text, self._clock(), follow_up=self._resolved if follow_up else None)

        today = turn.date_anchor
        answers = tuple(item.answer for item in turn.clarifications)
        with timings.measure("schema_retrieval"):
            snapshot = self._schema.get()
        clarification = known_ambiguity(turn.question, answers, today)
        if clarification is not None:
            return self._accept(turn, IntentTurn(IntentResponse(status="clarification", message=clarification)))

        required = set()
        if turn.follow_up is not None:
            previous = turn.follow_up.plan
            if not snapshot.permits(previous):
                return self._accept(turn, IntentTurn(IntentResponse(
                    status="unsupported", message="The previous plan is no longer available. Ask a new question.",
                )))
            required = {previous.entities.base, *previous.entities.related}
        relevant_text = " ".join((turn.question, *answers))
        schema = snapshot
        if snapshot.tables and not is_small(
            snapshot, self.settings.schema_small_max_tables, self.settings.schema_small_max_columns,
        ):
            fields = metric_fields(snapshot, relevant_text)
            if turn.follow_up:
                fields.update(turn.follow_up.plan.column_refs)
            required.update(field.split(".", 1)[0] for field in fields)
            pages = catalog_pages(snapshot, self.settings.schema_catalog_page_bytes)
            try:
                selected = []
                for index, page in enumerate(pages, 1):
                    selector = selection_request(snapshot, turn, required, page, index, len(pages))
                    selection, _ = budget.call("selection", self._provider.select_tables, selector)
                    names = {table["name"] for table in page["tables"]}
                    if any(item.name not in names for item in selection.selected_tables):
                        raise ValueError("Unknown table in catalog page")
                    selected.extend(selection.selected_tables)
                selection = TableSelection(selected_tables=tuple(selected))
                schema = reconstruct(snapshot, selection, required, fields)
            except ProviderError as error:
                if error.failure.code != "invalid_response":
                    raise
                schema = self._fallback(snapshot, budget, pages)
            except ValueError:
                schema = self._fallback(snapshot, budget, pages)
        if not schema.tables:
            return self._accept(turn, IntentTurn(IntentResponse(
                status="unsupported", message="The reader has no accessible tables for this question.",
            )))
        request = IntentRequest(
            question=turn.question,
            schema_context=render_intent_context(schema, today, relevant_text),
            clarifications=turn.clarifications,
            follow_up=turn.follow_up,
        )
        result, request, schema = self.generate(request, schema, snapshot, budget)
        response = unresolved_intent(request, result.intent, today)
        if response.plan is not None and not (schema.permits(response.plan) and snapshot.permits(response.plan)):
            response = IntentResponse(
                status="unsupported", message="The model referenced tables, fields, or joins outside the selected schema.",
            )
        return self._accept(turn, IntentTurn(
            response, result.provider, result.model, result.usage, request, schema, today, snapshot,
        ), remember=remember)

    def _fallback(self, snapshot, budget, pages):
        self._reserve_expansion(budget)
        if len(pages) > 1:
            raise SchemaRecoveryError("schema_selection_failed", "Invalid selection for a multi-page catalog.")
        return snapshot

    def _reserve_expansion(self, budget):
        if budget.expansions >= self.settings.schema_max_expansions:
            raise SchemaRecoveryError("schema_recovery_exhausted", "Schema expansion limit reached.")
        budget.expansions += 1

    def generate(self, request, schema, snapshot, budget, *, stage="intent"):
        context = json.loads(request.schema_context)
        initial_intent = stage == "intent"
        retried_unavailable = False
        while True:
            if schema != snapshot:
                context["schema_is_partial"] = True
            else:
                context.pop("schema_is_partial", None)
            request = request.model_copy(update={"schema_context": json.dumps(context, separators=(",", ":"))})
            try:
                result = budget.call(stage, self._provider.generate_intent, request)
            except ProviderError as error:
                failure = error.failure
                if (
                    failure.provider == "gemini" and failure.code == "unavailable"
                    and not retried_unavailable and len(budget.usage) < budget.limit
                ):
                    retried_unavailable = True
                    continue
                if (
                    failure.code != "invalid_response" or not initial_intent or schema == snapshot
                    or budget.expansions >= self.settings.schema_max_expansions
                    or len(budget.usage) >= budget.limit
                ):
                    raise
                if "catalog" in context:
                    expanded_context = {key: value for key, value in context.items()
                                        if key not in {"catalog", "catalog_page", "catalog_pages", "schema_is_partial"}}
                    expanded_context["schema"] = asdict(snapshot)
                    expanded_context["business_terms"] = [asdict(term) for term in visible_terms(snapshot)]
                    size = len(json.dumps(expanded_context, separators=(",", ":")).encode("utf-8"))
                    if size > self.settings.schema_catalog_page_bytes:
                        if context.get("schema_reply_invalid"):
                            raise
                        context["schema_reply_invalid"] = True
                        continue
                    self._reserve_expansion(budget)
                    schema = snapshot
                    context = expanded_context
                    stage = "recovery"
                    continue
                # An invalid first reply may have been an unsuccessful catalog request.
                action = "get_schema_catalog"
            else:
                access = result.intent
                if access.status != "schema_required":
                    return result, request, schema
                action = access.action
            if action == "get_schema_catalog":
                pages = catalog_pages(snapshot, self.settings.schema_catalog_page_bytes, compact=True)
                index = context.get("catalog_page", 0)
                if index >= len(pages):
                    raise SchemaRecoveryError("schema_no_progress", "The catalog was already supplied.")
                context["catalog"] = pages[index]["tables"]
                context["catalog_page"] = index + 1
                context["catalog_pages"] = len(pages)
            else:
                try:
                    expanded = expand_schema(snapshot, schema, access.tables)
                except ValueError as error:
                    raise SchemaRecoveryError("schema_unknown_table", "Requested table is unavailable.") from error
                if expanded == schema:
                    raise SchemaRecoveryError("schema_no_progress", "The requested details were already supplied.")
                schema = expanded
                context["schema"] = asdict(schema)
                context["business_terms"] = [asdict(term) for term in visible_terms(schema)]
                context.pop("schema_reply_invalid", None)
            self._reserve_expansion(budget)
            stage = "recovery"

    def _accept(self, turn: _PendingQuestion, result: IntentTurn, *, remember: bool = True) -> IntentTurn:
        response = result.intent
        if response.status == "clarification":
            if len(turn.clarifications) < self._max_clarifications:
                self._pending = replace(turn, asking=response.message)
                return result
            result = replace(result, intent=IntentResponse(
                status="unsupported", message="Clarification limit reached. Ask a new, more specific question.",
            ))
        self._pending = None
        if remember and response.plan is not None and result.request is not None:
            self.remember(result.request, response.plan)
        return result


def create_intent_session(app: AppSettings, reader: ReaderSettings) -> IntentSession:
    return IntentSession(
        create_provider(app), SchemaCache(partial(discover_schema, reader)),
        settings=app, max_clarification_turns=app.max_clarification_turns,
    )
