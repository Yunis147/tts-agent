"""Execute the original validation-approved payload using the MySQL reader."""

from contextlib import suppress
from dataclasses import dataclass
from time import perf_counter

import mysql.connector
from mysql.connector import Error

from server.config.settings import ReaderSettings
from server.core.query_builder import CompiledQuery
from server.core.query_validation import ValidationResult, approved_payload
from server.database.execution_errors import ExecutionFailure, QueryExecutionError, classify_mysql_error


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    columns: tuple[str, ...]
    rows: tuple[tuple[object, ...], ...]
    limit_reached: bool
    elapsed_ms: float
    payload: CompiledQuery


class ReadOnlyExecutor:
    def __init__(self, settings: ReaderSettings, *, timeout_ms: int = 5000, max_rows: int = 100) -> None:
        if not isinstance(settings, ReaderSettings):
            raise TypeError("The executor requires ReaderSettings")
        if type(timeout_ms) is not int or not 1 <= timeout_ms <= 4294967295 or type(max_rows) is not int or max_rows <= 0:
            raise ValueError("Set a valid positive SELECT timeout and row cap")
        self._settings = settings
        self._timeout_ms = timeout_ms
        self._max_rows = max_rows

    def execute(self, validation: ValidationResult) -> ExecutionResult:
        payload = approved_payload(validation)
        if payload is None or payload.row_limit > self._max_rows:
            raise QueryExecutionError(ExecutionFailure(
                "policy", "approval_required", "Execution requires a validated payload within the row cap."
            ))

        started = perf_counter()
        settings = self._settings
        connection = None
        cursor = None
        statement_started = False
        try:
            connection = mysql.connector.connect(
                host=settings.host, port=settings.port, database=settings.database, user=settings.user,
                password=settings.password.get_secret_value(), connection_timeout=settings.connect_timeout,
                read_timeout=settings.read_timeout, write_timeout=settings.write_timeout,
                allow_local_infile=False, buffered=False, use_pure=True,
            )
            with connection.cursor() as session:
                session.execute("SET SESSION max_execution_time = %s", (self._timeout_ms,))
            connection.start_transaction(readonly=True)
            cursor = connection.cursor(prepared=True)
            statement_started = True
            cursor.execute(payload.sql, payload.parameters)
            columns = tuple(cursor.column_names)
            rows = tuple(tuple(row) for row in cursor.fetchmany(size=payload.row_limit))
        except Error as error:
            raise QueryExecutionError(classify_mysql_error(error, statement_started=statement_started)) from None
        finally:
            if cursor is not None:
                with suppress(Error):
                    cursor.close()
            if connection is not None:
                with suppress(Error):
                    connection.close()
        return ExecutionResult(columns, rows, len(rows) == payload.row_limit, (perf_counter() - started) * 1000, payload)
