from collections.abc import Iterator
from contextlib import contextmanager
from time import perf_counter

from server.llm.provider import ProviderError


class StageTimings:
    """Accumulate stage durations for one turn, including failed attempts."""

    def __init__(self) -> None:
        self._milliseconds: dict[str, float] = {}

    @contextmanager
    def measure(self, stage: str) -> Iterator[None]:
        started = perf_counter()
        try:
            yield
        finally:
            elapsed = (perf_counter() - started) * 1000
            self._milliseconds[stage] = self._milliseconds.get(stage, 0.0) + elapsed

    def snapshot(self) -> tuple[tuple[str, float], ...]:
        return tuple((stage, round(elapsed, 2)) for stage, elapsed in self._milliseconds.items())


class ModelBudget:
    def __init__(self, limit, timings, usage):
        self.limit = limit
        self.timings = timings
        self.usage = usage
        self.expansions = 0
        self.stages = []

    def call(self, stage, operation, request):
        if len(self.usage) >= self.limit:
            raise SchemaRecoveryError("model_budget", "The model-call budget for this turn was exhausted.")
        self.stages.append(stage)
        try:
            with self.timings.measure("model"), self.timings.measure(stage):
                result = operation(request)
        except ProviderError as error:
            self.usage.append(error.failure.usage)
            raise
        self.usage.append(result[1] if stage == "selection" else result.usage)
        return result


class SchemaRecoveryError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
