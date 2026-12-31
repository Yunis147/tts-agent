from typing import Literal

from server.models.intent import Contract, NonBlank, QueryPlan
from server.models.provider import TokenUsage


class ReviewRequest(Contract):
    question: NonBlank
    plan: QueryPlan
    sql: NonBlank
    bound_values_json: NonBlank


class ReviewAdvice(Contract):
    verdict: Literal["correct", "incorrect", "uncertain"]
    reason: NonBlank


class ReviewResult(Contract):
    advice: ReviewAdvice
    usage: TokenUsage = TokenUsage()
