from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain
from webarchiver.site_ai.agent_generation import run_agent_generation
from webarchiver.site_ai.generation_inputs import (
    apex_for_generation_request,
    apex_id_from_capture_result,
    pending_site_ai_package as find_pending_site_ai_package,
    production_site_ai_package as find_production_site_ai_package,
    is_trial_or_blocked_result,
)
from webarchiver.site_ai.generation_workflow import (
    generate_for_apex as run_generation_for_apex,
    rewrite_frozen_package as run_rewrite_frozen_package,
)
from webarchiver.site_ai.policy import ApexGenerationSignal, GenerationTriggerPolicy
from webarchiver.site_ai.routing import route_script_id_for_apex
from webarchiver.storage.factory import build_artifact_storage


class SiteAiCrawlerGenerationService:
    """Threshold-triggered per-site crawler generation."""

    def __init__(
        self,
        *,
        policy: GenerationTriggerPolicy | None = None,
        storage_factory: Callable[[], Any] | None = None,
        now_fn: Callable[[], datetime] | None = None,
        agent_generation_fn: Callable[..., dict[str, object]] | None = None,
    ) -> None:
        self.policy = policy or GenerationTriggerPolicy()
        self._storage_factory = storage_factory or build_artifact_storage
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._agent_generation_fn = agent_generation_fn or run_agent_generation

    def maybe_generate_after_capture_result(
        self,
        db: Session,
        result: dict[str, object],
        *,
        url: str | None = None,
    ) -> dict[str, object] | None:
        if not isinstance(db, Session) or not isinstance(result, dict):
            return None
        if is_trial_or_blocked_result(result):
            return None
        apex_id = apex_id_from_capture_result(db, result, url=url)
        if apex_id is None:
            return None
        return self.maybe_generate_for_apex_id(db, apex_id)

    def maybe_generate_for_apex_id(self, db: Session, apex_domain_id: int) -> dict[str, object] | None:
        if not isinstance(db, Session):
            return None
        apex = (
            db.query(ApexDomain)
            .filter(ApexDomain.id == apex_domain_id, ApexDomain.is_deleted.is_(False))
            .one_or_none()
        )
        if apex is None:
            return None
        signal = self.generation_signal(db, apex)
        if not signal.eligible:
            return {"status": "not_eligible", "apex_domain_id": apex.id, "signal": signal.as_dict()}
        return self.generate_for_apex(db, apex, signal)

    def request_generation_for_apex(
        self,
        db: Session,
        *,
        apex_domain_id: int | None = None,
        apex_hostname: str | None = None,
    ) -> dict[str, object]:
        apex = apex_for_generation_request(db, apex_domain_id=apex_domain_id, apex_hostname=apex_hostname)
        signal = self.generation_signal(db, apex)
        if not signal.eligible and signal.reason.startswith("site_ai_package_"):
            return {"status": "not_eligible", "apex_domain_id": apex.id, "signal": signal.as_dict()}
        manual_signal = ApexGenerationSignal(
            eligible=True,
            reason="manual_request",
            trigger="manual_request",
            success_count=signal.success_count,
            failure_count=signal.failure_count,
            generation_score=signal.generation_score,
            site_ai_generation_attempt_count=signal.site_ai_generation_attempt_count,
            next_generation_score=signal.next_generation_score,
            route_script_id=signal.route_script_id,
        )
        return self.generate_for_apex(db, apex, manual_signal)

    def generation_signal(self, db: Session, apex: ApexDomain) -> ApexGenerationSignal:
        route_script_id = route_script_id_for_apex(apex)
        production_site_ai_package = find_production_site_ai_package(db, apex_domain_id=apex.id)
        pending_site_ai_package = find_pending_site_ai_package(db, apex_domain_id=apex.id)
        success_count = int(apex.success_count or 0)
        failure_count = int(apex.failure_count or 0)
        attempt_count = int(getattr(apex, "site_ai_generation_attempt_count", 0) or 0)
        generation_score = success_count * self.policy.success_score_weight + failure_count * self.policy.failure_score_weight
        next_generation_score = (attempt_count + 1) * self.policy.generation_score_threshold

        def _signal(*, eligible: bool, reason: str, trigger: str | None) -> ApexGenerationSignal:
            return ApexGenerationSignal(
                eligible=eligible,
                reason=reason,
                trigger=trigger,
                success_count=success_count,
                failure_count=failure_count,
                generation_score=generation_score,
                site_ai_generation_attempt_count=attempt_count,
                next_generation_score=next_generation_score,
                route_script_id=route_script_id,
            )

        if production_site_ai_package is not None:
            return _signal(eligible=False, reason="already_routed", trigger=None)
        if pending_site_ai_package is not None:
            return _signal(eligible=False, reason=f"site_ai_package_{pending_site_ai_package.status}", trigger=None)
        if generation_score > next_generation_score:
            return _signal(eligible=True, reason="generation_score_threshold", trigger="generation_score_threshold")
        return _signal(eligible=False, reason="generation_score_below_attempt_threshold", trigger=None)

    def generate_for_apex(
        self,
        db: Session,
        apex: ApexDomain,
        signal: ApexGenerationSignal,
    ) -> dict[str, object]:
        return run_generation_for_apex(
            db,
            apex,
            signal,
            now_fn=self._now_fn,
            agent_generation_fn=self._agent_generation_fn,
            storage_factory=self._storage_factory,
        )

    def rewrite_frozen_package(
        self,
        db: Session,
        *,
        package_id: int,
        instruction: str | None = None,
    ) -> dict[str, object]:
        return run_rewrite_frozen_package(
            db,
            package_id=package_id,
            instruction=instruction,
            now_fn=self._now_fn,
            agent_generation_fn=self._agent_generation_fn,
            storage_factory=self._storage_factory,
        )


__all__ = ["SiteAiCrawlerGenerationService"]
