from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class GenerationTriggerPolicy:
    success_score_weight: int = 10
    failure_score_weight: int = 1
    generation_score_threshold: int = 100

    def __post_init__(self) -> None:
        for field_name in (
            "success_score_weight",
            "failure_score_weight",
            "generation_score_threshold",
        ):
            value = getattr(self, field_name)
            if isinstance(value, bool) or value < 1:
                raise ValueError(f"{field_name} must be >= 1")


@dataclass(frozen=True, slots=True)
class ApexGenerationSignal:
    eligible: bool
    reason: str
    trigger: str | None
    success_count: int
    failure_count: int
    generation_score: int
    site_ai_generation_attempt_count: int
    next_generation_score: int
    route_script_id: int

    def as_dict(self) -> dict[str, object]:
        return {
            "eligible": self.eligible,
            "reason": self.reason,
            "trigger": self.trigger,
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "generation_score": self.generation_score,
            "site_ai_generation_attempt_count": self.site_ai_generation_attempt_count,
            "next_generation_score": self.next_generation_score,
            "route_script_id": self.route_script_id,
        }
