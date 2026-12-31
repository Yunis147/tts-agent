from collections import defaultdict
from hashlib import sha256
from itertools import groupby
import re

from sqlalchemy import text

from server.config.settings import ReaderSettings
from server.database.connection import reader_engine
from server.models.schema import Column, Key, Relationship, SchemaSnapshot, Table

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")

_COLUMNS = text("""
    SELECT c.TABLE_NAME, c.COLUMN_NAME, c.DATA_TYPE, c.IS_NULLABLE
    FROM information_schema.COLUMNS AS c
    JOIN information_schema.TABLES AS t
      ON t.TABLE_SCHEMA = c.TABLE_SCHEMA AND t.TABLE_NAME = c.TABLE_NAME
    WHERE c.TABLE_SCHEMA = :schema AND t.TABLE_TYPE = 'BASE TABLE'
      AND FIND_IN_SET('select', LOWER(c.PRIVILEGES)) > 0
    ORDER BY c.TABLE_NAME, c.ORDINAL_POSITION
""")

_KEYS = text("""
    SELECT k.TABLE_NAME, k.CONSTRAINT_NAME, t.CONSTRAINT_TYPE, k.COLUMN_NAME,
           k.REFERENCED_TABLE_SCHEMA, k.REFERENCED_TABLE_NAME, k.REFERENCED_COLUMN_NAME
    FROM information_schema.KEY_COLUMN_USAGE AS k
    JOIN information_schema.TABLE_CONSTRAINTS AS t
      ON t.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA AND t.TABLE_SCHEMA = k.TABLE_SCHEMA
      AND t.TABLE_NAME = k.TABLE_NAME AND t.CONSTRAINT_NAME = k.CONSTRAINT_NAME
    WHERE k.TABLE_SCHEMA = :schema AND t.CONSTRAINT_TYPE IN ('PRIMARY KEY', 'UNIQUE', 'FOREIGN KEY')
    ORDER BY k.TABLE_NAME, k.CONSTRAINT_NAME, t.CONSTRAINT_TYPE, k.ORDINAL_POSITION
""")

_RETAIL_NAMES = {
    ("orders", ("customer_id",), "customers", ("id",)): "customer_orders",
    ("order_items", ("order_id",), "orders", ("id",)): "order_line_items",
    ("order_items", ("product_id",), "products", ("id",)): "product_line_items",
}


def discover_schema(settings: ReaderSettings) -> SchemaSnapshot:
    """Read structural metadata from the configured schema using the reader account."""
    engine = reader_engine(settings)
    try:
        with engine.connect() as connection:
            columns = connection.execute(_COLUMNS, {"schema": settings.database}).all()
            keys = connection.execute(_KEYS, {"schema": settings.database}).all()
    finally:
        engine.dispose()

    columns_by_table: dict[str, list[Column]] = defaultdict(list)
    for table, column, data_type, nullable in columns:
        if _IDENTIFIER.fullmatch(table) and _IDENTIFIER.fullmatch(column):
            columns_by_table[table].append(Column(column, data_type.lower(), nullable == "YES"))
    visible = {
        table: {column.name for column in items} for table, items in columns_by_table.items()
    }

    relations: list[Relationship] = []
    keys_by_table: dict[str, list[Key]] = defaultdict(list)
    used_names: set[str] = set()
    for (table, name, kind), group in groupby(keys, key=lambda row: tuple(row[:3])):
        rows = list(group)
        source_columns = tuple(row[3] for row in rows)
        if not set(source_columns).issubset(visible.get(table, set())):
            continue
        if kind != "FOREIGN KEY":
            keys_by_table[table].append(Key(name, "primary" if kind == "PRIMARY KEY" else "unique", source_columns))
            continue

        target_schema, target = rows[0][4:6]
        target_columns = tuple(row[6] for row in rows)
        if target_schema != settings.database or not set(target_columns).issubset(visible.get(target, set())):
            continue
        signature = (table, source_columns, target, target_columns)
        preferred = _RETAIL_NAMES.get(signature, name)
        if not _IDENTIFIER.fullmatch(preferred) or preferred in used_names:
            digest = sha256(repr((name, signature)).encode()).hexdigest()[:24]
            preferred = f"relationship_{digest}"
        used_names.add(preferred)
        relations.append(Relationship(preferred, table, target, source_columns, target_columns))

    return SchemaSnapshot(
        tuple(Table(name, tuple(items), tuple(keys_by_table[name])) for name, items in columns_by_table.items()),
        tuple(relations),
    )
