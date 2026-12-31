from dataclasses import dataclass
from typing import Literal

from server.models.intent import QueryPlan


@dataclass(frozen=True)
class Column:
    name: str
    data_type: str
    nullable: bool


@dataclass(frozen=True)
class Key:
    name: str
    kind: Literal["primary", "unique"]
    columns: tuple[str, ...]


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[Column, ...]
    keys: tuple[Key, ...] = ()


@dataclass(frozen=True)
class Relationship:
    name: str
    source: str
    target: str
    source_columns: tuple[str, ...]
    target_columns: tuple[str, ...]


@dataclass(frozen=True)
class SchemaSnapshot:
    tables: tuple[Table, ...]
    relationships: tuple[Relationship, ...] = ()

    def permits(self, plan: QueryPlan) -> bool:
        tables = {table.name: table for table in self.tables}
        entities = (plan.entities.base, *plan.entities.related)
        if any(name not in tables for name in entities):
            return False

        fields = {
            f"{name}.{column.name}": column.data_type
            for name in entities
            for column in tables[name].columns
        }
        if any(field not in fields for field in plan.column_refs):
            return False
        if any(fields[item.field] not in {"date", "datetime", "timestamp"} for item in plan.date_ranges):
            return False

        relations = {edge.name: edge for edge in self.relationships}
        joined = {plan.entities.base}
        for entity, join in zip(plan.entities.related, plan.joins, strict=True):
            edge = relations.get(join.relationship)
            if edge is None:
                return False
            endpoints = {edge.source, edge.target}
            if entity not in endpoints or not endpoints.intersection(joined):
                return False
            joined.add(entity)
        return True
