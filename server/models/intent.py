from datetime import date
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from pydantic_core import PydanticCustomError


class Contract(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, hide_input_in_errors=True, allow_inf_nan=False
    )


Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")]
ColumnRef = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}\.[A-Za-z_][A-Za-z0-9_]{0,63}$")
]
NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Scalar = str | int | float | bool


class Entities(Contract):
    base: Identifier
    related: tuple[Identifier, ...] = ()


class Join(Contract):
    type: Literal["inner", "left"]
    relationship: Identifier


class Predicate(Contract):
    op: Literal["eq", "ne", "gt", "gte", "lt", "lte", "in", "like", "is_null", "is_not_null"]
    value: Scalar | tuple[Scalar, ...] | None = None

    @model_validator(mode="after")
    def check_operand(self) -> Self:
        if self.op in {"is_null", "is_not_null"}:
            valid = self.value is None
        elif self.op == "in":
            valid = isinstance(self.value, tuple) and bool(self.value)
        elif self.op == "like":
            valid = isinstance(self.value, str)
        else:
            valid = self.value is not None and not isinstance(self.value, tuple)
        if not valid:
            raise ValueError("operand does not match the predicate operator")
        return self


class Filter(Predicate):
    field: ColumnRef


class Having(Predicate):
    metric: Identifier


class Metric(Contract):
    alias: Identifier
    function: Literal["count", "sum", "avg", "min", "max"]
    field: ColumnRef | None = None
    distinct: bool = False

    @model_validator(mode="after")
    def check_field(self) -> Self:
        if self.field is None and (self.function != "count" or self.distinct):
            raise ValueError("only a nondistinct row count may omit the field")
        return self


class DateRange(Contract):
    field: ColumnRef
    start_inclusive: date
    end_exclusive: date

    @model_validator(mode="after")
    def check_bounds(self) -> Self:
        if self.start_inclusive >= self.end_exclusive:
            raise ValueError("the start date must be earlier than the exclusive end date")
        return self


class OrderBy(Contract):
    field: ColumnRef | None = None
    metric: Identifier | None = None
    direction: Literal["asc", "desc"]

    @model_validator(mode="after")
    def check_sort_key(self) -> Self:
        if (self.field is None) == (self.metric is None):
            raise ValueError("sort by exactly one field or metric")
        return self


class QueryPlan(Contract):
    operation: Literal["select"]
    entities: Entities
    projections: tuple[ColumnRef, ...] = ()
    filters: tuple[Filter, ...] = ()
    # Every group is an AND expression. Groups are OR-ed with each other.
    filter_groups: tuple[Annotated[tuple[Filter, ...], Field(min_length=1)], ...] = ()
    joins: tuple[Join, ...] = ()
    metrics: tuple[Metric, ...] = ()
    distinct: bool = False
    group_by: tuple[ColumnRef, ...] = ()
    having: tuple[Having, ...] = ()
    date_ranges: tuple[DateRange, ...] = ()
    order_by: tuple[OrderBy, ...] = ()
    limit: Annotated[int, Field(gt=0)] | None = None

    @model_validator(mode="after")
    def check_references(self) -> Self:
        tables = (self.entities.base, *self.entities.related)
        relationships = {join.relationship for join in self.joins}
        if len(set(tables)) != len(tables):
            raise ValueError("entities must be unique")
        if len(relationships) != len(self.entities.related) or len(relationships) != len(self.joins):
            raise ValueError("each related entity requires a distinct relationship")
        if not self.projections and not self.metrics:
            raise ValueError("select at least one projection or metric")

        aliases = {metric.alias for metric in self.metrics}
        if len(aliases) != len(self.metrics):
            raise ValueError("metric aliases must be unique")
        for reference in (*self.having, *self.order_by):
            if reference.metric is not None and reference.metric not in aliases:
                raise ValueError("undefined metric alias in HAVING or ORDER BY")

        if any(field.partition(".")[0] not in tables for field in self.column_refs):
            raise ValueError("a field refers to an undeclared entity")
        return self

    @property
    def column_refs(self) -> tuple[str, ...]:
        return (
            *self.projections,
            *self.group_by,
            *(item.field for item in self.filters),
            *(item.field for group in self.filter_groups for item in group),
            *(item.field for item in self.date_ranges),
            *(item.field for item in self.metrics if item.field is not None),
            *(item.field for item in self.order_by if item.field is not None),
        )


class Clarification(Contract):
    question: NonBlank
    answer: NonBlank


class FollowUpContext(Contract):
    question: NonBlank
    clarifications: tuple[Clarification, ...] = ()
    plan: QueryPlan


class IntentRequest(Contract):
    question: NonBlank
    schema_context: NonBlank
    previous_plan: QueryPlan | None = None
    correction_feedback: NonBlank | None = None
    clarifications: tuple[Clarification, ...] = ()
    follow_up: FollowUpContext | None = None

    @model_validator(mode="after")
    def check_correction(self) -> Self:
        if (self.previous_plan is None) != (self.correction_feedback is None):
            raise ValueError("provide both a previous plan and sanitized correction feedback")
        return self


class IntentResponse(Contract):
    status: Literal["plan", "clarification", "unsupported", "schema_required"]
    action: Literal["get_schema_catalog", "get_table_schema"] | None = None
    reason: NonBlank | None = None
    tables: tuple[NonBlank, ...] = ()
    plan: QueryPlan | None = None
    message: NonBlank | None = None

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.status == "schema_required":
            if self.plan is not None:
                raise PydanticCustomError("schema_request_with_plan", "Schema requests cannot include a query plan")
            if self.action is None:
                raise PydanticCustomError("schema_action_missing", "Schema requests require an action")
            if self.action == "get_table_schema" and not self.tables:
                raise PydanticCustomError("schema_table_names_missing", "Table detail requests require exact table names")
            if self.action == "get_schema_catalog" and self.tables:
                raise PydanticCustomError("schema_catalog_with_table_names", "Catalog requests cannot include table names")
            return self
        if self.action or self.reason or self.tables:
            raise ValueError("Schema access requires schema_required status")
        if self.status == "plan":
            valid = self.plan is not None and self.message is None
        else:
            valid = self.plan is None and self.message is not None
        if not valid:
            raise ValueError("plan status requires only a plan; other statuses require only a message")
        return self
