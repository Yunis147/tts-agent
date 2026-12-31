"""Fail-closed MySQL AST policy for the controlled SELECT builder."""

from datetime import date, datetime, time
from decimal import Decimal
import math
import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.tokens import TokenType

from server.core.query_builder import CompiledQuery
from server.models.schema import Relationship, SchemaSnapshot

_MAX_SQL_BYTES = 32768
_MAX_PARAMETERS = 512
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
_ALLOWED_ARGS = {
    exp.Select: {"expressions", "from_", "joins", "where", "group", "having", "order", "limit", "distinct"},
    exp.From: {"this"},
    exp.Table: {"this"},
    exp.Column: {"this", "table"},
    exp.Identifier: {"this", "quoted"},
    exp.Join: {"this", "on", "side", "kind"},
    exp.Alias: {"this", "alias"},
    exp.Where: {"this"},
    exp.Group: {"expressions"},
    exp.Having: {"this"},
    exp.Order: {"expressions"},
    exp.Ordered: {"this", "desc", "nulls_first"},
    exp.Limit: {"expression"},
    exp.Distinct: {"expressions"},
    exp.Placeholder: set(),
    exp.Star: set(),
    exp.Null: set(),
    exp.Paren: {"this"},
    exp.Not: {"this"},
    exp.In: {"this", "expressions"},
    exp.Count: {"this", "big_int"},
    **dict.fromkeys((exp.Sum, exp.Avg, exp.Min, exp.Max), {"this"}),
    **dict.fromkeys((exp.And, exp.Or, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Is, exp.Like), {"this", "expression"}),
}


class SQLPolicyError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def _valid_binding(value: object) -> bool:
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is Decimal:
        return value.is_finite()
    if type(value) in {datetime, time}:
        return value.tzinfo is None
    return type(value) in {date, int, str, bool}


def _parse(payload: CompiledQuery) -> tuple[exp.Select, int]:
    if type(payload.sql) is not str or not payload.sql or len(payload.sql) > _MAX_SQL_BYTES:
        raise SQLPolicyError("query_size", "SQL is empty or exceeds the validation size limit.")
    if not payload.sql.isascii() or "\x00" in payload.sql:
        raise SQLPolicyError("unsupported_syntax", "SQL contains characters outside the builder syntax.")
    try:
        tokens = sqlglot.tokenize(payload.sql, read="mysql")
        if any(token.comments for token in tokens):
            raise SQLPolicyError("unsupported_syntax", "SQL comments and hints are outside the builder syntax.")
        if any(token.token_type is TokenType.SEMICOLON for token in tokens):
            raise SQLPolicyError("single_select_required", "Expected one SELECT without statement separators.")
        if tokens and tokens[0].token_type is TokenType.SELECT and any(token.token_type is TokenType.INTO for token in tokens):
            raise SQLPolicyError("unsupported_syntax", "SELECT INTO is outside the read-only builder grammar.")
        statements = sqlglot.parse(payload.sql, read="mysql")
    except (SqlglotError, RecursionError):
        raise SQLPolicyError("invalid_sql", "SQL could not be parsed as a supported MySQL statement.") from None
    if len(statements) != 1 or type(statements[0]) is not exp.Select:
        raise SQLPolicyError("single_select_required", "Expected one MySQL SELECT statement.")
    return statements[0], sum(token.token_type is TokenType.PLACEHOLDER for token in tokens)


def _check_nodes(tree: exp.Select) -> None:
    for node in tree.walk():
        kind = type(node)
        allowed = _ALLOWED_ARGS.get(kind)
        if allowed is None and isinstance(node, exp.Func):
            raise SQLPolicyError("function_not_allowed", "SQL uses a function outside the aggregate allowlist.")
        if allowed is None or any(
            value is not None and value != [] and name not in allowed for name, value in node.args.items()
        ):
            raise SQLPolicyError("unsupported_syntax", "SQL contains a construct outside the read-only builder grammar.")
        if node is not tree and kind is exp.Select:
            raise SQLPolicyError("unsupported_syntax", "Nested SELECT statements are outside the builder grammar.")
        if kind is exp.Star and type(node.parent) is not exp.Count:
            raise SQLPolicyError("unsupported_syntax", "A wildcard may only appear in COUNT(*).")
        if kind is exp.Identifier:
            if node.quoted and _IDENTIFIER.fullmatch(node.name):
                continue
            # SQLAlchemy appends a numeric suffix when projected names collide.
            parent = node.parent
            if (
                isinstance(parent, exp.Alias) and node.arg_key == "alias" and isinstance(parent.this, exp.Column)
                and re.fullmatch(rf"{re.escape(parent.this.name)}_[1-9][0-9]*", node.name)
            ):
                continue
            raise SQLPolicyError("invalid_identifier", "SQL identifiers must use names emitted by the builder.")


def _edge_matches(edge: Relationship, actual: list[frozenset[tuple[str, str]]]) -> bool:
    if not edge.source_columns or len(edge.source_columns) != len(edge.target_columns):
        return False
    expected = [
        frozenset(((edge.source, source), (edge.target, target)))
        for source, target in zip(edge.source_columns, edge.target_columns, strict=True)
    ]
    return len(actual) == len(expected) and set(actual) == set(expected)


def _check_tables_and_joins(tree: exp.Select, schema: SchemaSnapshot) -> set[str]:
    visible = {table.name for table in schema.tables}
    base = tree.args.get("from_")
    if not isinstance(base, exp.From) or not isinstance(base.this, exp.Table):
        raise SQLPolicyError("table_not_allowed", "The SELECT must read from an approved base table.")
    if base.this.name not in visible:
        raise SQLPolicyError("table_not_allowed", "SQL mentions a table outside the authorized schema.")
    joined = {base.this.name}
    for join in tree.args.get("joins", []):
        if not isinstance(join.this, exp.Table) or join.this.name not in visible:
            raise SQLPolicyError("table_not_allowed", "SQL mentions a table outside the authorized schema.")
        name = join.this.name
        condition = join.args.get("on")
        style = (join.side, join.kind)
        if name in joined or condition is None or style not in {("", "INNER"), ("", ""), ("LEFT", "OUTER"), ("LEFT", "")}:
            raise SQLPolicyError("join_not_allowed", "Only INNER and LEFT joins with approved keys are allowed.")
        keys = []
        for equality in condition.flatten() if isinstance(condition, exp.And) else (condition,):
            if type(equality) is not exp.EQ or not all(
                type(operand) is exp.Column for operand in (equality.this, equality.expression)
            ):
                raise SQLPolicyError("join_not_allowed", "Join predicates must match approved key columns.")
            keys.append(frozenset(
                (operand.table, operand.name) for operand in (equality.this, equality.expression)
            ))
        if not any(
            name in {edge.source, edge.target}
            and bool({edge.source, edge.target} & joined)
            and _edge_matches(edge, keys)
            for edge in schema.relationships
        ):
            raise SQLPolicyError("join_not_allowed", "The join keys do not match an approved relationship.")
        joined.add(name)
    return joined


def check_sql_policy(payload: CompiledQuery, schema: SchemaSnapshot, *, max_rows: int) -> exp.Select:
    """Parse the exact payload without transforming it into executable SQL."""
    if type(max_rows) is not int or max_rows <= 0:
        raise ValueError("The configured row cap must be a positive integer.")
    if type(payload.parameters) is not tuple or len(payload.parameters) > _MAX_PARAMETERS:
        raise SQLPolicyError("binding_limit", "The payload must use a bounded tuple of parameters.")
    if any(not _valid_binding(value) for value in payload.parameters):
        raise SQLPolicyError("invalid_binding", "A bound parameter has an unsupported type or value.")

    tree, placeholder_count = _parse(payload)
    _check_nodes(tree)
    tables = _check_tables_and_joins(tree, schema)
    fields = {(table.name, column.name) for table in schema.tables if table.name in tables for column in table.columns}
    if any((column.table, column.name) not in fields for column in tree.find_all(exp.Column)):
        raise SQLPolicyError("column_not_allowed", "SQL mentions a field outside the authorized tables.")

    if placeholder_count != len(payload.parameters) or sum(1 for _ in tree.find_all(exp.Placeholder)) != placeholder_count:
        raise SQLPolicyError("binding_count", "SQL placeholders and bound values do not match.")
    limit = tree.args.get("limit")
    if (
        not isinstance(limit, exp.Limit) or type(limit.expression) is not exp.Placeholder
        or not payload.parameters or type(payload.parameters[-1]) is not int
        or type(payload.row_limit) is not int or payload.parameters[-1] != payload.row_limit
        or not 0 < payload.row_limit <= max_rows
    ):
        raise SQLPolicyError("row_limit", "SQL must use the final bound value as a valid row limit.")
    return tree
