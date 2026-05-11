from __future__ import annotations
"""Legacy compatibility module.

Prefer importing frontier orchestration from ``webarchiver.application.frontier``.
"""

from datetime import UTC, timedelta
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.application.frontier import FrontierRunner as _FrontierRunner
from webarchiver.application.frontier import RuntimeFrontierItem, _DOMAIN_QUOTA_WINDOW
from webarchiver.db.models import Url
from webarchiver.domain_stats import record_domain_failure, record_domain_success
from webarchiver.scheduler.path_heuristics import (
    LatestUrlState,
    PathHeuristicHints,
    evaluate_path_heuristics,
    is_retry_candidate,
    is_revisit_candidate,
)
from webarchiver.application.script_execution import (
    ScriptExecutionService,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)

_DOMAIN_QUOTA_LIMIT = 2


class FrontierRunner(_FrontierRunner):
    def __init__(
        self,
        *,
        script_execution: ScriptExecutionService | None = None,
        evaluate_path_heuristics_fn: Callable[[str, LatestUrlState], Any] | None = None,
        record_domain_failure_fn: Callable[..., None] | None = None,
        record_domain_success_fn: Callable[..., None] | None = None,
        is_retry_candidate_fn: Callable[[LatestUrlState], bool] | None = None,
        is_revisit_candidate_fn: Callable[[LatestUrlState], bool] | None = None,
    ) -> None:
        super().__init__(
            script_execution=script_execution or ScriptExecutionService(),
            evaluate_path_heuristics_fn=evaluate_path_heuristics_fn
            or (lambda url, latest_state=None: evaluate_path_heuristics(url, latest_state=latest_state)),
            record_domain_failure_fn=record_domain_failure_fn
            or (lambda *args, **kwargs: record_domain_failure(*args, **kwargs)),
            record_domain_success_fn=record_domain_success_fn
            or (lambda *args, **kwargs: record_domain_success(*args, **kwargs)),
            is_retry_candidate_fn=is_retry_candidate_fn or (lambda latest_state: is_retry_candidate(latest_state)),
            is_revisit_candidate_fn=is_revisit_candidate_fn
            or (lambda latest_state: is_revisit_candidate(latest_state)),
        )
