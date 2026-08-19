"""Codex turn and stream transport failures."""

from __future__ import annotations


class CodexAgentTurnError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        metrics: dict[str, object] | None = None,
        timed_out: bool = False,
        budget_exhausted: bool = False,
        inconclusive: bool = False,
    ) -> None:
        self.metrics = dict(metrics or {})
        self.timed_out = bool(timed_out)
        self.budget_exhausted = bool(budget_exhausted)
        self.inconclusive = bool(inconclusive)
        super().__init__(message)


class _CodexStreamBudgetExceeded(RuntimeError):
    def __init__(self, limit: str) -> None:
        self.limit = limit
        super().__init__(f"site-ai Codex stream budget exhausted: {limit}")


class _CodexStreamProgressTimeout(RuntimeError):
    def __init__(self, stage: str, timeout_seconds: float) -> None:
        self.stage = stage
        self.timeout_seconds = timeout_seconds
        super().__init__(
            "site-ai Codex stream made no substantive progress within its bound"
        )
