"""Host learning functions and the immutable snapshots they return."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypeAlias

from aichiver.keyword_matcher import KeywordMatcherSnapshot

from .rpc import current_call, expose

LearningFamily: TypeAlias = Literal[
    "page_direct",
    "html_link_direct",
    "html_link_one_hop_expansion",
    "html_link_discovery",
]
LearningRuntimeMode: TypeAlias = Literal[
    "disabled",
    "shadow",
    "training",
    "admission",
    "active",
    "expansion_active",
]


@dataclass(frozen=True, slots=True)
class LearningDecisionPolicy:
    """Operation-frozen rollout and discovery policy served by the owner."""

    mode: LearningRuntimeMode
    aggregate_top_k: int
    aggregate_power: float
    admission_threshold: float
    admission_floor: float
    cold_exploration: float
    mature_exploration: float
    fast_feedback_probability: float
    uniform_exploration_probability: float

    @property
    def predicts(self) -> bool:
        return self.mode != "disabled"

    @property
    def updates(self) -> bool:
        return self.mode in {
            "training",
            "admission",
            "active",
            "expansion_active",
        }

    @property
    def changes_admission(self) -> bool:
        return self.mode in {"admission", "active", "expansion_active"}

    @property
    def gates_sweep(self) -> bool:
        return self.mode in {"active", "expansion_active"}

    @property
    def uses_expansion_value(self) -> bool:
        return self.mode == "expansion_active"


@dataclass(frozen=True, slots=True)
class LearningFamilyLineage:
    family: LearningFamily
    model_lineage: str
    feature_schema_version: int
    calibration_contract: str
    served_update_counter: int


@dataclass(frozen=True, slots=True)
class LearningLineageSnapshot:
    """Immutable model lineage and discovery-policy snapshot."""

    families: tuple[LearningFamilyLineage, ...] = ()
    decision_policy: LearningDecisionPolicy | None = None
    keyword_matcher: KeywordMatcherSnapshot | None = None


predict_page = expose("learning.predict_page")
predict_links_batch = expose("learning.predict_links_batch")
_status_lineage = expose("learning.status_lineage")


def status_lineage() -> LearningLineageSnapshot:
    """Read the lineage once per call; later reads in the same call reuse it."""
    memo = current_call().memo
    if "learning.status_lineage" not in memo:
        memo["learning.status_lineage"] = _status_lineage()
    return memo["learning.status_lineage"]


__all__ = [
    "KeywordMatcherSnapshot",
    "LearningDecisionPolicy",
    "LearningFamily",
    "LearningFamilyLineage",
    "LearningLineageSnapshot",
    "LearningRuntimeMode",
    "predict_page",
    "predict_links_batch",
    "status_lineage",
]
