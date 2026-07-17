"""Slice budgets for active crawl plans, charged at platform fetch paths.

A plan invocation runs under ``slice_budget(...)``; every capture that
crosses ``CaptureOrchestrator.capture`` charges one fetch first. When the
fetch or time budget is exhausted the charge raises ``BudgetExhausted``,
which the plan script lets fly (its cursor already lives in its own custom
table), and the scheduler reschedules the plan for the next tick — continue,
not failure.

The active budget is a ContextVar so it follows the plan's call chain through
nested routed captures without threading a parameter through every layer.
Direct networking or CPU/DB work performed by a script does not pass this
cooperative accounting point.
Paths with no active budget (sweep workers, passive dispatch) charge nothing.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field


class BudgetExhausted(RuntimeError):
    """The current plan slice used up its fetch or time budget."""


@dataclass(slots=True)
class SliceBudget:
    max_fetches: int | None = None
    max_seconds: float | None = None
    clock: object = time.monotonic
    started_at: float = field(default=0.0)
    fetches: int = 0

    def __post_init__(self) -> None:
        self.started_at = self.clock()

    def charge_fetch(self) -> None:
        if self.max_seconds is not None and self.clock() - self.started_at >= self.max_seconds:
            raise BudgetExhausted(f"slice time budget spent ({self.max_seconds}s)")
        if self.max_fetches is not None and self.fetches >= self.max_fetches:
            raise BudgetExhausted(f"slice fetch budget spent ({self.max_fetches})")
        self.fetches += 1


_ACTIVE_BUDGET: ContextVar[SliceBudget | None] = ContextVar(
    "webarchiver_slice_budget",
    default=None,
)


@contextmanager
def slice_budget(
    *,
    max_fetches: int | None = None,
    max_seconds: float | None = None,
    clock=time.monotonic,
):
    budget = SliceBudget(max_fetches=max_fetches, max_seconds=max_seconds, clock=clock)
    token = _ACTIVE_BUDGET.set(budget)
    try:
        yield budget
    finally:
        _ACTIVE_BUDGET.reset(token)


def charge_active_fetch() -> None:
    """Charge one fetch against the active slice budget, if any."""
    budget = _ACTIVE_BUDGET.get()
    if budget is not None:
        budget.charge_fetch()


__all__ = ["BudgetExhausted", "SliceBudget", "charge_active_fetch", "slice_budget"]
