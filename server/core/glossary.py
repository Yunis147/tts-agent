from dataclasses import dataclass

from server.core.schema_context import mentions
from server.models.schema import SchemaSnapshot


@dataclass(frozen=True)
class BusinessTerm:
    name: str
    field: str
    definition: str
    aliases: tuple[str, ...] = ()


_TERMS = (
    BusinessTerm("total spending", "orders.total_amount", "Sum order totals over the requested customers and period.", ("spending", "spent")),
    BusinessTerm("gross order total", "orders.total_amount", "Sum stored order totals. Refunds and other deductions are not represented.", ("gross revenue",)),
    BusinessTerm("order count", "orders.id", "Count orders; use distinct order IDs if a join duplicates orders."),
    BusinessTerm("customer count", "customers.id", "Count customers; use distinct customer IDs if a join duplicates customers."),
    BusinessTerm("active customer", "customers.status", "Filter the status column to the literal value active."),
)


def visible_terms(schema: SchemaSnapshot) -> tuple[BusinessTerm, ...]:
    columns = {f"{table.name}.{column.name}" for table in schema.tables for column in table.columns}
    return tuple(term for term in _TERMS if term.field in columns)


def metric_fields(schema: SchemaSnapshot, text: str) -> set[str]:
    return {
        term.field for term in visible_terms(schema)
        if any(mentions(text, name) for name in (term.name, *term.aliases))
    }


def metric_tables(schema: SchemaSnapshot, text: str) -> set[str]:
    return {field.split(".", 1)[0] for field in metric_fields(schema, text)}
