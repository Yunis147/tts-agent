"""Compile a schema-approved SELECT plan into an immutable MySQL payload."""

from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from operator import eq, ge, gt, le, lt, ne

from sqlalchemy import and_, column, distinct, func, or_, select, table
from sqlalchemy.dialects.mysql.mysqlconnector import dialect
from sqlalchemy.sql import ColumnElement, FromClause, quoted_name

from server.models.intent import Metric, Predicate, QueryPlan, Scalar
from server.models.schema import SchemaSnapshot

BoundValue = Scalar | Decimal | date | datetime | time

_MYSQL = dialect(paramstyle="qmark")
_COMPARISONS = {"eq": eq, "ne": ne, "gt": gt, "gte": ge, "lt": lt, "lte": le}
_AGGREGATES = {"count": func.count, "sum": func.sum, "avg": func.avg, "min": func.min, "max": func.max}
_INTEGERS = {"tinyint", "smallint", "mediumint", "int", "integer", "bigint", "year", "bit", "bool", "boolean"}
_FIXED_POINT = {"decimal", "numeric", "fixed"}
_FLOATS = {"float", "double", "real"}
_NUMERIC = _INTEGERS | _FIXED_POINT | _FLOATS
_TEXT = {"char", "varchar", "tinytext", "text", "mediumtext", "longtext", "enum", "set"}
_DATE_PARSERS = {"date": date.fromisoformat, "datetime": datetime.fromisoformat, "timestamp": datetime.fromisoformat, "time": time.fromisoformat}


class QueryBuildError(ValueError):
    """The plan cannot be represented by the supported, schema-approved SQL."""


@dataclass(frozen=True, slots=True)
class CompiledQuery:
    sql: str
    parameters: tuple[BoundValue, ...]
    row_limit: int


def _typed_value(value: Scalar, data_type: str) -> BoundValue:
    if data_type in _TEXT and isinstance(value, str):
        return value
    if data_type in _INTEGERS and type(value) is int:
        return value
    if data_type in {"bool", "boolean", "bit", "tinyint"} and isinstance(value, bool):
        return int(value)
    if data_type in _FIXED_POINT and type(value) in (int, float):
        return Decimal(str(value))
    if data_type in _FLOATS and type(value) in (int, float):
        return value
    parser = _DATE_PARSERS.get(data_type)
    if parser is not None and isinstance(value, str):
        try:
            parsed = parser(value)
            if not isinstance(parsed, (datetime, time)) or parsed.tzinfo is None:
                return parsed
        except ValueError:
            pass
    raise QueryBuildError(f"Filter value does not match MySQL type {data_type}.")


def _predicate(expression: ColumnElement, condition: Predicate, data_type: str) -> ColumnElement:
    operation = condition.op
    value = condition.value
    if operation == "is_null":
        return expression.is_(None)
    if operation == "is_not_null":
        return expression.is_not(None)
    if operation == "in" and isinstance(value, tuple) and value:
        return expression.in_(tuple(_typed_value(item, data_type) for item in value))
    if operation == "like" and data_type in _TEXT and isinstance(value, str):
        return expression.like(value)
    if operation in _COMPARISONS and value is not None and not isinstance(value, tuple):
        return _COMPARISONS[operation](expression, _typed_value(value, data_type))
    raise QueryBuildError("Unsupported predicate or operand.")


def _aggregate(metric: Metric, fields: dict[str, ColumnElement], types: dict[str, str]) -> tuple[ColumnElement, str]:
    if metric.field is None:
        return func.count(), "bigint"

    field_type = types[metric.field]
    if metric.function in {"sum", "avg"} and field_type not in _NUMERIC:
        raise QueryBuildError("SUM and AVG require a numeric field.")
    expression = fields[metric.field]
    if metric.distinct:
        expression = distinct(expression)
    if metric.function == "count":
        output_type = "bigint"
    elif metric.function in {"sum", "avg"} and field_type not in _FLOATS:
        output_type = "decimal"
    else:
        output_type = field_type
    return _AGGREGATES[metric.function](expression), output_type


def _from_clause(plan: QueryPlan, schema: SchemaSnapshot, tables: dict[str, FromClause]) -> FromClause:
    edges = {edge.name: edge for edge in schema.relationships}
    source = tables[plan.entities.base]
    for name, join in zip(plan.entities.related, plan.joins, strict=True):
        edge = edges[join.relationship]
        left, right = tables[edge.source], tables[edge.target]
        if (
            not edge.source_columns or len(edge.source_columns) != len(edge.target_columns)
            or any(key not in left.c for key in edge.source_columns)
            or any(key not in right.c for key in edge.target_columns)
        ):
            raise QueryBuildError("The approved relationship has missing or incomplete join columns.")
        on_clause = and_(*(
            left.c[left_key] == right.c[right_key]
            for left_key, right_key in zip(edge.source_columns, edge.target_columns, strict=True)
        ))
        source = source.join(tables[name], on_clause, isouter=join.type == "left")
    return source


def compile_query(plan: QueryPlan, schema: SchemaSnapshot, *, max_rows: int = 100) -> CompiledQuery:
    if type(max_rows) is not int or max_rows <= 0:
        raise QueryBuildError("The result row cap must be a positive integer.")
    limit = max_rows if plan.limit is None else plan.limit
    if not 0 < limit <= max_rows:
        raise QueryBuildError("The requested LIMIT is outside the configured row cap.")
    if not schema.permits(plan):
        raise QueryBuildError("The plan contains unauthorized tables, fields, date fields, or joins.")

    sort_fields = {sort.field for sort in plan.order_by if sort.field is not None}
    groups = set(plan.group_by)
    if (plan.metrics or groups) and (set(plan.projections) | sort_fields) - groups:
        raise QueryBuildError("Nonaggregate projections and sort fields must appear in GROUP BY.")
    if plan.distinct and sort_fields - set(plan.projections):
        raise QueryBuildError("DISTINCT requires each nonaggregate sort field to be selected.")
    projection_names = {field.split(".", 1)[1].casefold() for field in plan.projections}
    if any(metric.alias.casefold() in projection_names for metric in plan.metrics):
        raise QueryBuildError("A metric alias conflicts with a projected column name.")
    if len({metric.alias.casefold() for metric in plan.metrics}) != len(plan.metrics):
        raise QueryBuildError("Metric aliases must be unique regardless of case.")

    table_names = {plan.entities.base, *plan.entities.related}
    visible = [entry for entry in schema.tables if entry.name in table_names]
    tables = {
        entry.name: table(
            quoted_name(entry.name, True),
            *(column(quoted_name(item.name, True)) for item in entry.columns),
        ) for entry in visible
    }
    fields = {f"{name}.{item.name}": item for name, entry in tables.items() for item in entry.c}
    types = {f"{entry.name}.{item.name}": item.data_type for entry in visible for item in entry.columns}
    metrics = {metric.alias: _aggregate(metric, fields, types) for metric in plan.metrics}

    statement = select(
        *(fields[name] for name in plan.projections),
        *(expression.label(quoted_name(alias, True)) for alias, (expression, _) in metrics.items()),
    ).select_from(_from_clause(plan, schema, tables))
    if plan.distinct:
        statement = statement.distinct()

    where = [_predicate(fields[item.field], item, types[item.field]) for item in plan.filters]
    if plan.filter_groups:
        where.append(or_(*(
            and_(*(_predicate(fields[item.field], item, types[item.field]) for item in group))
            for group in plan.filter_groups
        )))
    for item in plan.date_ranges:
        where.extend((fields[item.field] >= item.start_inclusive, fields[item.field] < item.end_exclusive))
    statement = statement.where(*where).group_by(*(fields[name] for name in plan.group_by))
    statement = statement.having(*(
        _predicate(metrics[item.metric][0], item, metrics[item.metric][1]) for item in plan.having
    ))
    order = []
    for item in plan.order_by:
        expression = fields[item.field] if item.field is not None else metrics[item.metric][0]
        order.append(expression.asc() if item.direction == "asc" else expression.desc())

    compiled = statement.order_by(*order).limit(limit).compile(
        dialect=_MYSQL, compile_kwargs={"render_postcompile": True},
    )
    params = compiled.params
    return CompiledQuery(str(compiled), tuple(params[name] for name in compiled.positiontup), limit)
