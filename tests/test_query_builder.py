from dataclasses import FrozenInstanceError
from datetime import date
from decimal import Decimal
import json

import pytest
from pydantic import ValidationError

from server.core.query_builder import QueryBuildError, compile_query
from server.models.intent import QueryPlan
from server.models.schema import Column, Relationship, SchemaSnapshot, Table


@pytest.fixture
def schema():
    return SchemaSnapshot(
        (
            Table("customers", (
                Column("id", "int", False), Column("name", "varchar", False), Column("city", "varchar", True),
            )),
            Table("orders", (
                Column("id", "int", False), Column("customer_id", "int", False),
                Column("total_amount", "decimal", False), Column("order_date", "date", False),
            )),
        ),
        (Relationship("customer_orders", "orders", "customers", ("customer_id",), ("id",)),),
    )


def plan(**changes):
    return QueryPlan.model_validate_json(json.dumps({
        "operation": "select", "entities": {"base": "customers"}, "projections": ["customers.id"],
        **changes,
    }))


def test_projects_only_approved_fields_and_binds_default_limit(schema):
    payload = compile_query(plan(projections=["customers.name"]), schema, max_rows=30)
    assert "SELECT `customers`.`name`" in payload.sql
    assert "FROM `customers`" in payload.sql
    assert payload.sql.rstrip().endswith("LIMIT ?")
    assert payload.parameters == (30,)
    assert payload.row_limit == 30
    with pytest.raises(FrozenInstanceError):
        payload.sql = "SELECT 1"


def test_rejects_unknown_identifiers_and_unapproved_joins(schema):
    with pytest.raises(QueryBuildError, match="unauthorized"):
        compile_query(plan(projections=["customers.private_value"]), schema)
    with pytest.raises(QueryBuildError, match="unauthorized"):
        compile_query(plan(entities={"base": "unlisted"}, projections=["unlisted.id"]), schema)
    with pytest.raises(QueryBuildError, match="unauthorized"):
        compile_query(plan(
            entities={"base": "customers", "related": ["orders"]},
            joins=[{"type": "inner", "relationship": "invented_join"}],
        ), schema)


def test_filter_groups_preserve_boolean_order_and_data_stays_bound(schema):
    sample = "Pune' OR 1=1 -- ?"
    query = plan(
        filters=[{"field": "customers.id", "op": "gt", "value": 1}],
        filter_groups=[
            [{"field": "customers.city", "op": "is_null"}],
            [
                {"field": "customers.city", "op": "in", "value": [sample, "Pune"]},
                {"field": "customers.name", "op": "like", "value": "A%"},
            ],
        ],
        order_by=[{"field": "customers.id", "direction": "desc"}, {"field": "customers.name", "direction": "asc"}],
        limit=2,
    )
    payload = compile_query(query, schema)
    assert sample not in payload.sql and "A%" not in payload.sql
    assert "AND (`customers`.`city` IS NULL OR `customers`.`city` IN (?, ?) AND `customers`.`name` LIKE ?)" in payload.sql
    assert "ORDER BY `customers`.`id` DESC, `customers`.`name` ASC" in payload.sql
    assert payload.parameters == (1, sample, "Pune", "A%", 2)
    assert compile_query(query, schema) == payload


@pytest.mark.parametrize(("cap", "limit"), [(0, None), (True, None), (10, 11)])
def test_limits_are_bounded(schema, cap, limit):
    with pytest.raises(QueryBuildError, match="positive integer|row cap"):
        compile_query(plan(limit=limit), schema, max_rows=cap)


@pytest.mark.parametrize("invalid", [0, -1, "5", True])
def test_plan_rejects_invalid_limits(invalid):
    with pytest.raises(ValidationError):
        plan(limit=invalid)


@pytest.mark.parametrize(("operation", "value"), [("eq", "7"), ("eq", True), ("like", "%7%"), ("in", [1, "7"])])
def test_typed_filters_reject_mismatched_values(schema, operation, value):
    with pytest.raises(QueryBuildError, match="Filter value|Unsupported predicate"):
        compile_query(plan(filters=[{"field": "customers.id", "op": operation, "value": value}]), schema)


@pytest.mark.parametrize(("kind", "keyword"), [("inner", " INNER JOIN "), ("left", " LEFT OUTER JOIN ")])
def test_join_uses_only_approved_keys(schema, kind, keyword):
    payload = compile_query(plan(
        entities={"base": "customers", "related": ["orders"]},
        joins=[{"type": kind, "relationship": "customer_orders"}],
    ), schema)
    assert f"FROM `customers`{keyword}`orders` ON `orders`.`customer_id` = `customers`.`id`" in payload.sql


def test_composite_keys_stay_together(schema):
    edges = (Relationship("composite", "orders", "customers", ("customer_id", "id"), ("id", "id")),)
    payload = compile_query(plan(
        entities={"base": "customers", "related": ["orders"]},
        joins=[{"type": "inner", "relationship": "composite"}],
    ), SchemaSnapshot(schema.tables, edges))
    assert "ON `orders`.`customer_id` = `customers`.`id` AND `orders`.`id` = `customers`.`id`" in payload.sql


def test_incomplete_join_columns_fail_closed(schema):
    edges = (Relationship("bad", "orders", "customers", ("customer_id",), ()),)
    with pytest.raises(QueryBuildError, match="join columns"):
        compile_query(plan(
            entities={"base": "customers", "related": ["orders"]},
            joins=[{"type": "inner", "relationship": "bad"}],
        ), SchemaSnapshot(schema.tables, edges))


def test_count_distinct_and_explicit_distinct_compile(schema):
    distinct_rows = compile_query(plan(projections=["customers.city"], distinct=True), schema)
    assert "SELECT DISTINCT `customers`.`city`" in distinct_rows.sql
    distinct_count = compile_query(plan(
        projections=[], metrics=[{"alias": "city_count", "function": "count", "field": "customers.city", "distinct": True}],
    ), schema)
    assert "count(DISTINCT `customers`.`city`) AS `city_count`" in distinct_count.sql


def test_distinct_rejects_unselected_sort_column(schema):
    with pytest.raises(QueryBuildError, match="sort field"):
        compile_query(plan(
            distinct=True, order_by=[{"field": "customers.name", "direction": "asc"}],
        ), schema)


def test_aggregate_rejects_invalid_input_and_non_grouped_projection(schema):
    with pytest.raises(QueryBuildError, match="GROUP BY"):
        compile_query(plan(metrics=[{"alias": "customer_count", "function": "count"}]), schema)
    with pytest.raises(QueryBuildError, match="numeric field"):
        compile_query(plan(
            projections=[], metrics=[{"alias": "total", "function": "sum", "field": "customers.city"}],
        ), schema)


def test_date_ranges_and_having_bind_values_in_wire_order(schema):
    payload = compile_query(plan(
        entities={"base": "customers", "related": ["orders"]},
        joins=[{"type": "inner", "relationship": "customer_orders"}],
        metrics=[{"alias": "total_spending", "function": "sum", "field": "orders.total_amount"}],
        group_by=["customers.id"], having=[{"metric": "total_spending", "op": "gt", "value": 5000}],
        date_ranges=[{"field": "orders.order_date", "start_inclusive": "2026-11-01", "end_exclusive": "2026-12-01"}],
        order_by=[{"metric": "total_spending", "direction": "desc"}],
        limit=10,
    ), schema)
    assert "WHERE `orders`.`order_date` >= ? AND `orders`.`order_date` < ?" in payload.sql
    assert "GROUP BY `customers`.`id`" in payload.sql
    assert "HAVING sum(`orders`.`total_amount`) > ?" in payload.sql
    assert "ORDER BY sum(`orders`.`total_amount`) DESC" in payload.sql
    assert payload.parameters == (date(2026, 11, 1), date(2026, 12, 1), Decimal("5000"), 10)


def test_unsupported_raw_sql_has_no_plan_field():
    with pytest.raises(ValidationError):
        plan(sql="SELECT 1")
    with pytest.raises(ValidationError):
        plan(operation="delete")
