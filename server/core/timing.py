from collections.abc import Iterator
from contextlib import contextmanager
from time import perf_counter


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
