from datetime import date
import json

import pytest

from server.core.calendar import calendar_context, mentioned_dates, relative_dates
from server.core.glossary import metric_tables, visible_terms
from server.core.schema_context import SchemaCache, relevant_schema
from server.models.schema import Column, Relationship, SchemaSnapshot, Table


@pytest.fixture
def retail_schema():
    return SchemaSnapshot(
        (
            Table("customers", (Column("id", "int", False), Column("city", "varchar", True), Column("status", "varchar", False))),
            Table("orders", (Column("id", "int", False), Column("customer_id", "int", False), Column("total_amount", "decimal", False), Column("order_date", "date", False))),
            Table("order_items", (Column("id", "int", False), Column("order_id", "int", False), Column("product_id", "int", False))),
            Table("products", (Column("id", "int", False), Column("name", "varchar", False))),
            Table("shipments", (Column("id", "int", False),)),
        ),
        (
            Relationship("customer_orders", "orders", "customers", ("customer_id",), ("id",)),
            Relationship("order_line_items", "order_items", "orders", ("order_id",), ("id",)),
            Relationship("product_line_items", "order_items", "products", ("product_id",), ("id",)),
        ),
    )


def test_selection_keeps_bridge_tables_and_excludes_unrelated_schema(retail_schema):
    selected = relevant_schema(retail_schema, "Which products did the customer buy?")
    assert {table.name for table in selected.tables} == {"customers", "orders", "order_items", "products"}
    assert len(selected.relationships) == 3
    assert relevant_schema(retail_schema, "Show me everything") is retail_schema
    assert [table.name for table in relevant_schema(retail_schema, "List cities").tables] == ["customers"]


def test_glossary_grounds_metric_in_its_visible_column(retail_schema):
    request = "Which customers spent the most?"
    required = metric_tables(retail_schema, request)
    selected = relevant_schema(retail_schema, request, required=required)
    assert {table.name for table in selected.tables} == {"customers", "orders"}
    assert any(term.name == "total spending" and term.field == "orders.total_amount" for term in visible_terms(selected))
    assert not any(term.name == "total spending" for term in visible_terms(relevant_schema(retail_schema, "customers")))


def test_schema_cache_ttl_force_refresh_and_invalid_lifetime(retail_schema):
    times = [0]
    expected = iter([retail_schema, SchemaSnapshot(()), retail_schema])
    cache = SchemaCache(lambda: next(expected), ttl_seconds=5, clock=lambda: times[0])
    assert cache.get() is retail_schema
    times[0] = 4
    assert cache.get() is retail_schema
    times[0] = 5
    assert cache.get() == SchemaSnapshot(())
    assert cache.get(refresh=True) is retail_schema
    with pytest.raises(ValueError):
        SchemaCache(lambda: retail_schema, ttl_seconds=0)


def test_failed_refresh_does_not_reuse_stale_schema(retail_schema):
    responses = iter([retail_schema, RuntimeError("discovery failure"), SchemaSnapshot(())])

    def load():
        item = next(responses)
        if isinstance(item, RuntimeError):
            raise item
        return item

    cache = SchemaCache(load)
    assert cache.get() is retail_schema
    with pytest.raises(RuntimeError, match="discovery failure"):
        cache.get(refresh=True)
    assert cache.get() == SchemaSnapshot(())


def test_date_boundaries_leap_month_year_change_monday_and_rolling():
    periods = relative_dates(date(2024, 3, 4), "last 7 days")
    assert periods["last month"] == (date(2024, 2, 1), date(2024, 3, 1))
    assert periods["today"] == (date(2024, 3, 4), date(2024, 3, 5))
    assert periods["yesterday"] == (date(2024, 3, 3), date(2024, 3, 4))
    assert periods["last week"] == periods["last 7 days"] == (date(2024, 2, 26), date(2024, 3, 4))
    assert relative_dates(date(2026, 1, 1))["last month"] == (date(2025, 12, 1), date(2026, 1, 1))
    assert mentioned_dates(date(2024, 3, 4), "orders last month") == {(date(2024, 2, 1), date(2024, 3, 1))}
    assert json.loads(json.dumps(calendar_context(date(2024, 3, 4), "last 7 days")))["timezone"] == "UTC"


def test_large_catalog_and_boundaries():
    from server.core.schema_context import is_small, catalog_pages
    from server.models.schema import Table, Column, SchemaSnapshot
    tables = tuple(Table(f"t{i}", tuple(Column(f"c{j}", "int", False) for j in range(10))) for i in range(100))
    assert is_small(SchemaSnapshot(tables[:20]), 20, 200)
    assert not is_small(SchemaSnapshot(tables[:21]), 20, 300)
    assert not is_small(SchemaSnapshot(tables[:20]), 20, 199)
    pages = catalog_pages(SchemaSnapshot(tables), 4000)
    assert len(pages) > 1
    assert [t["name"] for page in pages for t in page["tables"]] == [t.name for t in tables]


def test_reconstruction_keeps_composite_keys_and_bridge():
    from server.core.schema_context import reconstruct
    from server.models.schema import Table, Column, SchemaSnapshot, Key, Relationship
    from server.models.schema_selection import TableSelection, SelectedTable
    columns = tuple(Column(name, "int", False) for name in ("id", "part", "link", "extra"))
    tables = tuple(Table(name, columns, (Key("pk", "primary", ("id", "part")),)) for name in ("a", "b", "c", "d"))
    edges = tuple(Relationship(source, source, target, ("link", "part"), ("id", "part"))
                  for source, target in (("a", "b"), ("b", "c")))
    snapshot = SchemaSnapshot(tables, edges)
    selection = TableSelection(selected_tables=tuple(SelectedTable(name=n, columns=("id",)) for n in ("a", "c")))
    result = reconstruct(snapshot, selection, set(), set())
    assert result.relationships == edges
    assert result.tables[1] == tables[1]
    assert [c.name for c in result.tables[0].columns] == ["id", "part", "link"]
    assert [c.name for c in result.tables[2].columns] == ["id", "part"]
