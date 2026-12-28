from datetime import date
import re

from server.core.calendar import mentioned_dates
from server.models.intent import IntentRequest, IntentResponse

_EXPLICIT_DATE = re.compile(
    r"\b(?:\d{4}(?:-\d{2}(?:-\d{2})?)?|(?:last|past) \d+ (?:weeks?|months?|years?))\b",
    re.IGNORECASE,
)
_UNSPECIFIED_PERIOD = re.compile(
    r"\b(?:during|in|for|over)\s+the\s+(?:date range|time range|time period|period)\b",
    re.IGNORECASE,
)


def known_ambiguity(question: str, answers: tuple[str, ...], today: date) -> str | None:
    resolved_text = " ".join((question, *answers))
    if re.search(r"\b(?:recent|recently|lately)\b", question, re.IGNORECASE):
        if not mentioned_dates(today, resolved_text) and not _EXPLICIT_DATE.search(resolved_text):
            return "What date range should I use for recent? For example, last week or the last 7 days."
    if _UNSPECIFIED_PERIOD.search(question):
        if not mentioned_dates(today, resolved_text) and not _EXPLICIT_DATE.search(resolved_text):
            return "Which date range should I use? Please specify the dates or month."
    if re.search(r"\brevenue\b", question, re.IGNORECASE):
        if not re.search(r"\b(?:gross|net|order totals)\b", resolved_text, re.IGNORECASE):
            return "Should revenue mean gross order totals, or net revenue after deductions?"
    return None


def unresolved_intent(request: IntentRequest, response: IntentResponse, today: date) -> IntentResponse:
    """Reject a provider plan that drops an unambiguous relative period."""
    if response.plan is None:
        return response
    # A clarification may replace a date phrase in the initial question.
    text = next(
        (answer.answer for answer in reversed(request.clarifications) if mentioned_dates(today, answer.answer)),
        request.question,
    )
    expected = mentioned_dates(today, text)
    actual = {(item.start_inclusive, item.end_exclusive) for item in response.plan.date_ranges}
    if len(expected) == 1 and not expected.issubset(actual):
        return IntentResponse(status="unsupported", message="The model did not preserve the requested date range.")
    return response
