import json

import pytest

from server.cli import run_cli
from server.config.settings import AppSettings, ReaderSettings
from server.core.query_pipeline import create_query_pipeline


@pytest.mark.live_provider
def test_live_cli_question_followup_and_clarification(pytestconfig, tmp_path):
    if pytestconfig.getoption("--live-provider") != "ollama":
        pytest.skip("This test uses local Ollama.")
    settings = AppSettings.from_env()
    assert settings.llm_provider == "ollama"
    inputs = iter([
        "How many customers are there?",
        "List the names of customers in Pune in alphabetical order.",
        "/followup Change the city filter from Pune to Hyderabad. Keep names in alphabetical order.",
        "How many orders were placed recently?",
        "November 2026, from November 1 inclusive to December 1 exclusive.",
        "Show each customer ID and their order count, including customers with zero orders. Sort by customer ID.",
        "/history", "/exit",
    ])
    output = []
    audit = tmp_path / "audit.jsonl"
    run_cli(
        create_query_pipeline(settings, ReaderSettings.from_env()), model=settings.llm_model,
        audit_path=audit, read=lambda _: next(inputs), write=output.append,
    )
    records = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()]
    assert [item["status"] for item in records] == ["success", "success", "success", "clarification", "success", "success"], output
    assert [item["model_calls"] for item in records] == [1, 1, 1, 0, 1, 1], output
    assert [item["rows"] for item in records] == [1, 2, 2, None, 1, 5], output
    for value in ("5", "Dev", "Kabir", "Asha", "Mira", "4", "3 | 0"):
        assert value in output, output
    print("\n".join(output))
