from collections import deque
from collections.abc import Callable, Iterable
from itertools import combinations
import re
import json
from dataclasses import asdict
from threading import Lock
from time import monotonic

from server.models.schema import SchemaSnapshot, Table
from server.models.schema_selection import TableSelection


class SchemaCache:
    def __init__(
        self,
        discover: Callable[[], SchemaSnapshot],
        *,
        ttl_seconds: int = 300,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("Schema cache lifetime must be positive")
        self._discover = discover
        self._clock = clock
        self._ttl = ttl_seconds
        self._lock = Lock()
        self._snapshot: SchemaSnapshot | None = None
        self._expires = 0.0

    def get(self, *, refresh: bool = False) -> SchemaSnapshot:
        with self._lock:
            if refresh or self._snapshot is None or self._clock() >= self._expires:
                self._snapshot = None
                self._snapshot = self._discover()
                self._expires = self._clock() + self._ttl
            return self._snapshot


def words(value: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[a-z0-9]+", value.casefold()))


def _singular(word: str) -> str:
    if len(word) > 3 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us")):
        return word[:-1]
    return word


def mentions(text: str, identifier: str) -> bool:
    tokens = tuple(map(_singular, words(text)))
    phrase = tuple(map(_singular, words(identifier)))
    return bool(phrase) and any(
        tokens[index:index + len(phrase)] == phrase for index in range(len(tokens))
    )


def _join_path(schema: SchemaSnapshot, start: str, target: str) -> tuple[str, ...]:
    queue = deque([(start,)])
    visited = {start}
    while queue:
        path = queue.popleft()
        if path[-1] == target:
            return path
        for edge in schema.relationships:
            if path[-1] == edge.source:
                neighbor = edge.target
            elif path[-1] == edge.target:
                neighbor = edge.source
            else:
                continue
            if neighbor not in visited:
                visited.add(neighbor)
                queue.append((*path, neighbor))
    return ()


def relevant_schema(
    schema: SchemaSnapshot, question: str, *, required: Iterable[str] = ()
) -> SchemaSnapshot:
    selected = set(required)
    columns: dict[str, set[str]] = {}
    for table in schema.tables:
        if mentions(question, table.name):
            selected.add(table.name)
        for column in table.columns:
            columns.setdefault(column.name, set()).add(table.name)
    for column, owners in columns.items():
        if len(owners) == 1 and mentions(question, column):
            selected.update(owners)
    if not selected:
        return schema

    for start, target in combinations(sorted(selected), 2):
        selected.update(_join_path(schema, start, target))
    return SchemaSnapshot(
        tuple(table for table in schema.tables if table.name in selected),
        tuple(edge for edge in schema.relationships if {edge.source, edge.target} <= selected),
    )


def is_small(schema: SchemaSnapshot, max_tables: int, max_columns: int) -> bool:
    return len(schema.tables) <= max_tables and sum(len(t.columns) for t in schema.tables) <= max_columns


def reconstruct(schema: SchemaSnapshot, selection: TableSelection, required: set[str],
                fields: set[str]) -> SchemaSnapshot:
    authorized = {t.name: {c.name for c in t.columns} for t in schema.tables}
    selected = {}
    for item in selection.selected_tables:
        if (item.name in selected or not item.columns or
                not set(item.columns) <= authorized.get(item.name, set())):
            raise ValueError("Invalid schema selection")
        selected[item.name] = set(item.columns)
    if not selected:
        raise ValueError("Empty schema selection")
    for field in fields:
        table, column = field.split(".", 1)
        selected.setdefault(table, set()).add(column)
    for name in required:
        selected.setdefault(name, set())
    return _project(schema, selected)


def _project(schema: SchemaSnapshot, selected: dict[str, set[str]]) -> SchemaSnapshot:
    connected = relevant_schema(schema, "", required=selected)
    for edge in connected.relationships:
        if edge.source in selected:
            selected[edge.source].update(edge.source_columns)
        if edge.target in selected:
            selected[edge.target].update(edge.target_columns)
    tables = []
    for table in connected.tables:
        if table.name in selected:
            columns = selected[table.name]
            for key in table.keys:
                columns.update(key.columns)
            table = Table(table.name, tuple(c for c in table.columns if c.name in columns), table.keys)
        tables.append(table)
    return SchemaSnapshot(tuple(tables), connected.relationships)


def expand_schema(snapshot: SchemaSnapshot, current: SchemaSnapshot, names: tuple[str, ...]) -> SchemaSnapshot:
    authorized = {t.name for t in snapshot.tables}
    if not set(names) <= authorized:
        raise ValueError("Unknown schema table")
    selected = {t.name: {c.name for c in t.columns} for t in current.tables}
    for table in snapshot.tables:
        if table.name in names:
            selected[table.name] = {column.name for column in table.columns}
    return _project(snapshot, selected)


def catalog_pages(schema: SchemaSnapshot, size: int, *, compact: bool = False) -> list[dict]:
    # Keep each table intact and include its incident relationships on its page.
    pages = []
    tables = []
    edges = []
    used = 0
    for table in schema.tables:
        if compact:
            entry = {"name": table.name, "columns": [c.name for c in table.columns]}
            links = []
        else:
            entry = asdict(table)
            links = [asdict(e) for e in schema.relationships if table.name in (e.source, e.target)]
        weight = len(json.dumps([entry, links], separators=(",", ":")).encode())
        if tables and used + weight > size:
            pages.append({"tables": tables, "relationships": edges})
            tables, edges, used = [], [], 0
        tables.append(entry)
        edges.extend(edge for edge in links if edge not in edges)
        used += weight
    if tables:
        pages.append({"tables": tables, "relationships": edges})
    return pages
