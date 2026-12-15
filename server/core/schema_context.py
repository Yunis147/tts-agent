from collections import deque
from collections.abc import Callable, Iterable
from itertools import combinations
import re
from threading import Lock
from time import monotonic

from server.models.schema import SchemaSnapshot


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
