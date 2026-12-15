from dataclasses import replace

import mysql.connector
import pytest
from mysql.connector.errors import ReadTimeoutError

from server.config.settings import ReaderSettings
from server.core.query_builder import compile_query
from server.core.query_validation import ValidationResult, validate_query
from server.database.execution_errors import QueryExecutionError, classify_mysql_error
from server.database.executor import ReadOnlyExecutor
from server.models.intent import QueryPlan
from server.models.schema import Column, SchemaSnapshot, Table


_SCHEMA = SchemaSnapshot((Table("customers", (Column("id", "int", False),)),))
_PLAN = QueryPlan.model_validate_json('''{
    "operation":"select","entities":{"base":"customers"},"projections":["customers.id"],"limit":2
}''')


class FakeCursor:
    def __init__(self, connection, phase):
        self.connection = connection
        self.phase = phase
        self.column_names = ("id",)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def execute(self, sql, params):
        self.connection.events.append((self.phase, sql, params))
        if self.phase == "query" and self.connection.error is not None:
            raise self.connection.error

    def fetchmany(self, *, size):
        self.connection.events.append(("fetch", size))
        return [(1,), (2,), (3,)][:size]

    def close(self):
        self.connection.events.append(("cursor_closed", self.phase))


class FakeConnection:
    def __init__(self, error=None):
        self.error = error
        self.events = []

    def cursor(self, *, prepared=False):
        return FakeCursor(self, "query" if prepared else "settings")

    def start_transaction(self, *, readonly):
        self.events.append(("transaction", readonly))

    def close(self):
        self.events.append(("disconnected",))


@pytest.mark.parametrize(("number", "started", "category", "code"), [
    (1054, True, "recoverable", "schema_changed"),
    (1146, True, "recoverable", "schema_changed"),
    (1055, True, "recoverable", "grouping_error"),
    (1292, True, "recoverable", "value_type_error"),
    (1054, False, "operational", "database_error"),
    (1142, True, "policy", "database_permission"),
    (1792, True, "policy", "database_permission"),
    (3024, True, "timeout", "database_timeout"),
    (1205, True, "timeout", "database_timeout"),
    (2003, False, "connection", "database_connection"),
    (2013, True, "connection", "database_connection"),
    (1064, True, "operational", "database_error"),
])
def test_error_classifier_exposes_only_controlled_feedback(number, started, category, code):
    error = mysql.connector.Error(errno=number, msg="private SQL, password and user value")
    failure = classify_mysql_error(error, statement_started=started)
    assert (failure.category, failure.code) == (category, code)
    assert "private" not in failure.message


def test_execution_preserves_original_sql_limits_fetch_and_closes(mysql_stub, monkeypatch):
    settings = ReaderSettings(DB_PASSWORD="fake-test-password", DB_READ_TIMEOUT=4, DB_WRITE_TIMEOUT=3)
    executor = ReadOnlyExecutor(settings, timeout_ms=1200, max_rows=2)
    payload = compile_query(_PLAN, _SCHEMA)
    report = validate_query(payload, _PLAN, _SCHEMA)
    web_calls = []

    def connect(**kwargs):
        web_calls.append(kwargs)
        return mysql_stub

    monkeypatch.setattr(mysql.connector, "connect", connect)
    result = executor.execute(report)
    assert result.payload is payload
    assert result.rows == ((1,), (2,)) and result.limit_reached
    assert result.columns == ("id",)
    assert web_calls[0]["user"] == "tts_agent_reader"
    assert (web_calls[0]["read_timeout"], web_calls[0]["write_timeout"]) == (4, 3)
    assert not web_calls[0]["allow_local_infile"] and not web_calls[0]["buffered"]
    assert mysql_stub.events == [
        ("settings", "SET SESSION max_execution_time = %s", (1200,)),
        ("cursor_closed", "settings"), ("transaction", True),
        ("query", payload.sql, payload.parameters), ("fetch", 2),
        ("cursor_closed", "query"), ("disconnected",),
    ]


@pytest.fixture
def mysql_stub():
    return FakeConnection()


def test_read_timeout_still_closes_cursor_and_reader_connection(monkeypatch):
    connection = FakeConnection(ReadTimeoutError(msg="private server details"))
    monkeypatch.setattr(mysql.connector, "connect", lambda **kwargs: connection)
    payload = compile_query(_PLAN, _SCHEMA)
    with pytest.raises(QueryExecutionError) as raised:
        ReadOnlyExecutor(ReaderSettings(DB_PASSWORD="fake")).execute(validate_query(payload, _PLAN, _SCHEMA))
    assert raised.value.failure.code == "database_timeout"
    assert "private" not in str(raised.value)
    assert connection.events[-2:] == [("cursor_closed", "query"), ("disconnected",)]


def test_executor_does_not_connect_with_unapproved_forged_or_replaced_result(monkeypatch):
    def connect(**kwargs):
        pytest.fail("Invalid payload reached the database")

    monkeypatch.setattr(mysql.connector, "connect", connect)
    original = compile_query(_PLAN, _SCHEMA)
    report = validate_query(original, _PLAN, _SCHEMA)
    executor = ReadOnlyExecutor(ReaderSettings(DB_PASSWORD="fake"))
    attempts = (
        ValidationResult("rejected"),
        ValidationResult("approved", approved_payload=original),
        replace(report, approved_payload=replace(original, parameters=(1,))),
    )
    for result in attempts:
        with pytest.raises(QueryExecutionError) as raised:
            executor.execute(result)
        assert raised.value.failure.code == "approval_required"
