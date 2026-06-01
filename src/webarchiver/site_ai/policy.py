from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class GenerationTriggerPolicy:
    successful_html_url_threshold: int = 10
    successful_url_threshold: int = 100
    failed_only_url_threshold: int = 10
    sample_limit: int = 10
    trial_url_limit: int = 3

    def __post_init__(self) -> None:
        for field_name in (
            "successful_html_url_threshold",
            "successful_url_threshold",
            "failed_only_url_threshold",
            "sample_limit",
            "trial_url_limit",
        ):
            value = getattr(self, field_name)
            if isinstance(value, bool) or value < 1:
                raise ValueError(f"{field_name} must be >= 1")


@dataclass(frozen=True, slots=True)
class ApexGenerationSignal:
    eligible: bool
    reason: str
    trigger: str | None
    successful_html_url_count: int
    successful_url_count: int
    failed_only_url_count: int
    route_script_id: int

    def as_dict(self) -> dict[str, object]:
        return {
            "eligible": self.eligible,
            "reason": self.reason,
            "trigger": self.trigger,
            "successful_html_url_count": self.successful_html_url_count,
            "successful_url_count": self.successful_url_count,
            "failed_only_url_count": self.failed_only_url_count,
            "route_script_id": self.route_script_id,
        }
