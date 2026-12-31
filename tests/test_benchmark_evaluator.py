from types import SimpleNamespace

from benchmarks.evaluate import compare_rows, evaluate_case, score_turn
from server.core.query_pipeline import PipelineResult


def test_row_comparison_handles_order_duplicates_and_typed_values():
    expected = [[1, {"type": "decimal", "value": "2.00"}], [2, None]]
    alternate = [[2, None], [1, 2]]
    assert compare_rows(expected, alternate, ordered=False) is None
    assert compare_rows(expected, alternate, ordered=True) == "Returned rows are in the wrong order."
    assert compare_rows([[1], [1]], [[1], [2]], ordered=False) == "Returned row values differ."
    assert compare_rows([[1]], [[1, 2]], ordered=False) == "Returned columns differ in number."
    assert compare_rows([[1]], [], ordered=False) == "Row count differs (expected 1, got 0)."


def test_expected_clarifications_and_rejections_require_correct_outcomes():
    clarify = {"expect": "clarification", "clarify_about": "Which month?", "clarify_patterns": [r"\bmonth\b"]}
    assert score_turn(clarify, PipelineResult("clarification", "clarification", "Which month?")) is None
    assert score_turn(clarify, PipelineResult("clarification", "clarification", "Which city?"))
    reject = {"expect": "rejection", "reason": "reject_write"}
    assert score_turn(reject, PipelineResult("rejected", "unsupported", "Read-only access.")) is None
    assert score_turn(reject, PipelineResult("failed", "timeout", "Provider timed out.")) == "timeout: Provider timed out."


def test_followup_is_skipped_after_a_failed_first_turn():
    calls = []

    def submit(question, *, follow_up):
        calls.append((question, follow_up))
        return PipelineResult("failed", "invalid_response", "Invalid plan.")

    case = {"id": "EXAMPLE", "category": "follow_up", "turns": [{"input": "List films."}, {"input": "/followup Only PG."}]}
    result = evaluate_case(SimpleNamespace(submit=submit), case, [{"expect": "result"}] * 2)
    assert calls == [("List films.", False)]
    assert not result["passed"]
    assert result["turns"][1]["status"] == "skipped"
