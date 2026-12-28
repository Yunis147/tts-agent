from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from functools import partial
import json

from server.config.settings import AppSettings, ReaderSettings
from server.core.ambiguity import known_ambiguity, unresolved_intent
from server.core.calendar import calendar_context, utc_today
from server.core.glossary import metric_tables, visible_terms
from server.core.schema_context import SchemaCache, relevant_schema
from server.core.timing import StageTimings
from server.database.discovery import discover_schema
from server.llm.factory import create_provider
from server.llm.provider import IntentProvider
from server.models.intent import Clarification, FollowUpContext, IntentRequest, IntentResponse, QueryPlan
from server.models.provider import ProviderName, TokenUsage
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
        max_clarification_turns: int = 3, clock: Callable[[], date] = utc_today,
    ) -> None:
        if max_clarification_turns < 0:
            raise ValueError("Clarification budget cannot be negative")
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
        self, text: str, *, follow_up: bool = False, remember: bool = True, timings: StageTimings | None = None,
    ) -> IntentTurn:
        if timings is None:
            timings = StageTimings()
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
        clarification = known_ambiguity(turn.question, answers, today)
        if clarification is not None:
            return self._accept(turn, IntentTurn(IntentResponse(status="clarification", message=clarification)))

        with timings.measure("schema_retrieval"):
            snapshot = self._schema.get()
        required = set()
        if turn.follow_up is not None:
            previous = turn.follow_up.plan
            if not snapshot.permits(previous):
                return self._accept(turn, IntentTurn(IntentResponse(
                    status="unsupported", message="The previous plan is no longer available. Ask a new question.",
                )))
            required = {previous.entities.base, *previous.entities.related}
        relevant_text = " ".join((turn.question, *answers))
        required.update(metric_tables(snapshot, relevant_text))
        schema = relevant_schema(snapshot, relevant_text, required=required)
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
        with timings.measure("model"):
            result = self._provider.generate_intent(request)
        response = unresolved_intent(request, result.intent, today)
        if response.plan is not None and not schema.permits(response.plan):
            response = IntentResponse(
                status="unsupported", message="The model referenced tables, fields, or joins outside the selected schema.",
            )
        return self._accept(turn, IntentTurn(
            response, result.provider, result.model, result.usage, request, schema, today,
        ), remember=remember)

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
        max_clarification_turns=app.max_clarification_turns,
    )
