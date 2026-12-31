import httpx

from benchmarks.diagnose import inspect_reply


def reply(content, *, done_reason="stop"):
    return httpx.Response(200, json={"done": True, "done_reason": done_reason, "message": {"content": content}})


def test_diagnostics_distinguish_incomplete_envelope_from_invalid_json():
    assert inspect_reply(reply("{", done_reason="length"))["stage"] == "ollama_envelope"
    event = inspect_reply(reply("{"))
    assert event["stage"] == "ollama_json"
    assert event["issues"][0]["type"] == "json_invalid"


def test_diagnostics_expose_missing_projection_with_candidate():
    event = inspect_reply(reply('{"status":"plan","plan":{"operation":"select","entities":{"base":"film"}}}'))
    assert event["stage"] == "plan_contract"
    assert "projection" in event["issues"][0]["msg"]
    assert event["candidate"]["plan"]["entities"]["base"] == "film"
    assert "input" not in event["issues"][0]


def test_diagnostics_record_valid_count_plan():
    event = inspect_reply(reply('{"status":"plan","plan":{"operation":"select","entities":{"base":"film"},"metrics":[{"function":"count","alias":"film_count"}]}}'))
    assert event["stage"] == "ollama_intent"
    assert event["intent"]["plan"]["metrics"][0]["function"] == "count"
