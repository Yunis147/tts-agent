import pytest
from pydantic import ValidationError

from server.config.settings import AppSettings, ReaderSettings, SetupSettings
from server.database.connection import reader_engine


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for model in (AppSettings, ReaderSettings, SetupSettings):
        for name, field in model.model_fields.items():
            monkeypatch.delenv(field.alias or name.upper(), raising=False)


def test_defaults_and_blank_thinking_mode(tmp_path):
    env = tmp_path / ".env"
    env.write_text("DB_PASSWORD=reader-password\nOLLAMA_THINK=\n", encoding="utf-8")
    app = AppSettings.from_env(env)
    reader = ReaderSettings.from_env(env)
    assert (app.llm_provider, app.ollama_think) == ("mock", None)
    assert (app.max_result_rows, app.select_timeout_ms, app.max_corrections) == (100, 5000, 3)
    assert app.v2_writes_enabled is False
    assert (reader.host, reader.port, reader.user) == ("localhost", 3306, "tts_agent_reader")


def test_environment_overrides_file_and_handles_false(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("MAX_RESULT_ROWS=10\nOLLAMA_THINK=true\n", encoding="utf-8")
    monkeypatch.setenv("MAX_RESULT_ROWS", "25")
    monkeypatch.setenv("OLLAMA_THINK", "false")
    config = AppSettings.from_env(env)
    assert config.max_result_rows == 25
    assert config.ollama_think is False


def test_reader_and_setup_settings_use_only_their_own_credentials(tmp_path):
    env = tmp_path / ".env"
    env.write_text("DB_ADMIN_USER=admin\nDB_ADMIN_PASSWORD=setup-secret\n", encoding="utf-8")
    setup = SetupSettings.from_env(env)
    with pytest.raises(ValidationError, match="DB_PASSWORD") as error:
        ReaderSettings.from_env(env)
    assert "setup-secret" not in str(error.value)
    assert "setup-secret" not in repr(setup)
    with pytest.raises(TypeError, match="ReaderSettings"):
        reader_engine(setup)

    env.write_text("DB_USER=reader\nDB_PASSWORD=reader-secret\n", encoding="utf-8")
    reader = ReaderSettings.from_env(env)
    assert reader.user == "reader"
    with pytest.raises(ValidationError, match="DB_ADMIN_PASSWORD"):
        SetupSettings.from_env(env)


def test_dotenv_keeps_literal_password_and_engine_masks_it(tmp_path):
    env = tmp_path / ".env"
    env.write_text("DB_PASSWORD='demo@/:${LITERAL}'\n", encoding="utf-8")
    engine = reader_engine(ReaderSettings.from_env(env))
    try:
        assert engine.url.password == "demo@/:${LITERAL}"
        assert "demo@" not in str(engine.url)
        assert engine.hide_parameters
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("DB_PORT", "65536"),
        ("DB_PASSWORD", ""),
        ("DB_CONNECT_TIMEOUT", "0"),
        ("DB_READ_TIMEOUT", "0"),
        ("DB_NAME", "invalid schema name"),
    ],
)
def test_invalid_reader_settings(monkeypatch, key, value):
    monkeypatch.setenv("DB_PASSWORD", "reader-secret")
    monkeypatch.setenv(key, value)
    with pytest.raises(ValidationError, match=key):
        ReaderSettings.from_env(None)


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("MAX_RESULT_ROWS", "0", "max_result_rows"),
        ("SELECT_TIMEOUT_MS", "-1", "select_timeout_ms"),
        ("MAX_CORRECTIONS", "4", "max_corrections"),
        ("MAX_LLM_CALLS_PER_TURN", "0", "max_llm_calls_per_turn"),
        ("MAX_CLARIFICATION_TURNS", "-1", "max_clarification_turns"),
        ("V2_WRITES_ENABLED", "true", "V2_WRITES_ENABLED"),
        ("OLLAMA_THINK", "maybe", "ollama_think"),
        ("LLM_PROVIDER", "unknown", "llm_provider"),
        ("LLM_PROVIDER", "ollama", "LLM_MODEL"),
    ],
)
def test_invalid_application_settings(monkeypatch, key, value, message):
    monkeypatch.setenv(key, value)
    with pytest.raises(ValidationError, match=message):
        AppSettings.from_env(None)


def test_missing_provider_key_is_reported_without_network(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    with pytest.raises(ValidationError, match="GEMINI_API_KEY"):
        AppSettings.from_env(None)


@pytest.mark.parametrize("setting", ["schema_small_max_tables", "schema_small_max_columns", "schema_max_expansions"])
def test_schema_limits_must_be_positive(setting):
    with pytest.raises(ValidationError):
        AppSettings(**{setting: 0})
