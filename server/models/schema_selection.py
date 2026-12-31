from server.models.intent import Clarification, Contract, NonBlank, QueryPlan


class SelectionRequest(Contract):
    question: NonBlank
    clarifications: tuple[Clarification, ...]
    previous_plan: QueryPlan | None
    required: tuple[str, ...]
    catalog: dict
    page: int = 1
    pages: int = 1
    business_terms: list[dict]


class SelectedTable(Contract):
    name: NonBlank
    columns: tuple[NonBlank, ...]


class TableSelection(Contract):
    selected_tables: tuple[SelectedTable, ...]
