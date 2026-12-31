"""Translate database failures without carrying driver-supplied text forward."""

from dataclasses import dataclass
from typing import Literal

from mysql.connector import Error
from mysql.connector.errors import ReadTimeoutError, WriteTimeoutError


@dataclass(frozen=True, slots=True)
class ExecutionFailure:
    category: Literal["recoverable", "policy", "timeout", "connection", "operational"]
    code: str
    message: str
    refresh_schema: bool = False


class QueryExecutionError(RuntimeError):
    def __init__(self, failure: ExecutionFailure) -> None:
        self.failure = failure
        super().__init__(failure.message)


def classify_mysql_error(error: Error, *, statement_started: bool) -> ExecutionFailure:
    number = error.errno
    if isinstance(error, (ReadTimeoutError, WriteTimeoutError)) or number in {1205, 3024}:
        return ExecutionFailure("timeout", "database_timeout", "MySQL did not finish within the configured timeout.")
    if number in {1040, 1045, 2002, 2003, 2005, 2006, 2013, 2055}:
        return ExecutionFailure("connection", "database_connection", "The MySQL reader connection could not be established or was lost.")
    if number in {1044, 1142, 1143, 1227, 1290, 1792}:
        return ExecutionFailure("policy", "database_permission", "MySQL refused the operation under its permission or read-only policy.")
    if statement_started and number in {1054, 1146, 1615}:
        return ExecutionFailure("recoverable", "schema_changed", "An approved table or field could not be used. Recheck the current schema.", True)
    if statement_started and number in {1055, 1140}:
        return ExecutionFailure("recoverable", "grouping_error", "Every selected nonaggregate field must be included in the grouping.")
    if statement_started and number in {1264, 1292, 1366}:
        return ExecutionFailure("recoverable", "value_type_error", "Check that filter values match the authorized field types.")
    return ExecutionFailure("operational", "database_error", "MySQL could not complete the read-only query.")
