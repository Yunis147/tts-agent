from decimal import Decimal, InvalidOperation

from server.models.intent import Contract, QueryPlan
from server.models.schema import SchemaSnapshot


def _equivalent_value(before: object, after: object) -> bool:
    if type(before) is type(after):
        if isinstance(before, tuple):
            return len(before) == len(after) and all(
                _equivalent_value(left, right) for left, right in zip(before, after)
            )
        return before == after
    if isinstance(before, str) and type(after) in {int, float}:
        try:
            number = Decimal(before)
            return number.is_finite() and number == Decimal(str(after))
        except InvalidOperation:
            return False
    if type(before) in {int, float} and type(after) in {int, float}:
        return before == after
    return False


def preserves_intent(original: QueryPlan, candidate: QueryPlan, schema: SchemaSnapshot) -> bool:
    """Allow repairs to representation while retaining the resolved query's meaning."""
    if (
        original.entities != candidate.entities or original.joins != candidate.joins
        or original.distinct != candidate.distinct or original.limit != candidate.limit
    ):
        return False

    columns = {f"{table.name}.{column.name}" for table in schema.tables for column in table.columns}
    replacements: dict[str, str] = {}

    def match_field(before: str | None, after: str | None) -> bool:
        if before == after:
            return before not in replacements
        if before is None or after not in columns or before in columns:
            return False
        if before.split(".", 1)[0] != after.split(".", 1)[0]:
            return False
        return replacements.setdefault(before, after) == after

    def match_items(before: tuple[Contract, ...], after: tuple[Contract, ...]) -> bool:
        if len(before) != len(after):
            return False
        for left, right in zip(before, after):
            old = left.model_dump()
            new = right.model_dump()
            if not match_field(old.pop("field", None), new.pop("field", None)):
                return False
            if not _equivalent_value(old.pop("value", None), new.pop("value", None)) or old != new:
                return False
        return True

    if len(original.projections) != len(candidate.projections) or not all(
        match_field(left, right) for left, right in zip(original.projections, candidate.projections)
    ):
        return False
    for section in ("filters", "metrics", "having", "date_ranges", "order_by"):
        if not match_items(getattr(original, section), getattr(candidate, section)):
            return False
    if len(original.filter_groups) != len(candidate.filter_groups) or not all(
        match_items(left, right) for left, right in zip(original.filter_groups, candidate.filter_groups)
    ):
        return False
    old_group = {replacements.get(name, name) for name in original.group_by}
    new_group = set(candidate.group_by)
    if old_group == new_group:
        return True
    return bool(original.metrics or original.group_by) and old_group <= new_group <= (
        old_group | set(candidate.projections)
    )
