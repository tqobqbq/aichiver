from __future__ import annotations

import random
from dataclasses import dataclass, field
from threading import RLock
from urllib.parse import urlsplit

from webarchiver.candidate_discovery.config import UrlFilterPolicy
from webarchiver.candidate_discovery.types import UrlCandidate


@dataclass(slots=True)
class StructuralThompsonSampler:
    arms: dict[str, tuple[float, float]] = field(default_factory=dict)
    _lock: RLock = field(default_factory=RLock)

    def sample_bonus(
        self,
        candidate: UrlCandidate,
        *,
        topic_bucket: str = "default",
        rng: random.Random | None = None,
    ) -> float:
        arm = structural_arm(candidate, topic_bucket=topic_bucket)
        with self._lock:
            alpha, beta = self.arms.get(arm, (1.0, 1.0))
        chooser = rng or random
        return chooser.betavariate(alpha, beta)

    def update(self, candidate: UrlCandidate, reward: float, *, topic_bucket: str = "default") -> None:
        arm = structural_arm(candidate, topic_bucket=topic_bucket)
        with self._lock:
            alpha, beta = self.arms.get(arm, (1.0, 1.0))
            if reward > 0:
                alpha += 1.0
            else:
                beta += 1.0
            self.arms[arm] = (alpha, beta)


THOMPSON = StructuralThompsonSampler()


def risk_aware_epsilon(candidate: UrlCandidate, *, base_epsilon: float = 0.05) -> float:
    risk = 0.0
    if candidate.decision == "hard_rejected":
        risk += 0.9
    elif candidate.decision == "soft_rejected":
        risk += 0.5
    risk += min(0.5, candidate.score.cost_penalty / 100.0)
    return max(0.0, min(base_epsilon, base_epsilon * (1.0 - min(1.0, risk))))


def choose_probe(
    candidates: list[UrlCandidate],
    *,
    policy: UrlFilterPolicy,
    rng: random.Random | None = None,
) -> UrlCandidate | None:
    chooser = rng or random
    if not candidates or chooser.random() >= policy.probe_probability:
        return None
    pool = _bounded_pool(candidates, policy)
    if not pool:
        return None
    weights = [_probe_weight(candidate, policy, chooser) for candidate in pool]
    total = sum(weights)
    if total <= 0:
        return chooser.choice(pool)
    threshold = chooser.random() * total
    running = 0.0
    for candidate, weight in zip(pool, weights, strict=False):
        running += weight
        if running >= threshold:
            return candidate
    return pool[-1]


def structural_arm(candidate: UrlCandidate, *, topic_bucket: str = "default") -> str:
    parts = urlsplit(candidate.url)
    host = (parts.hostname or "").lower()
    path_class = candidate.score.feature_log.get("path_class") or _path_class(parts.path)
    region = candidate.dom_region or "unknown"
    return f"{host}|{path_class}|{topic_bucket}|{region}"


def _bounded_pool(candidates: list[UrlCandidate], policy: UrlFilterPolicy) -> list[UrlCandidate]:
    hard = _sorted_by_probe_quality(
        [candidate for candidate in candidates if candidate.decision == "hard_rejected"]
    )[: min(policy.probe_hard_rejected_pool_limit, policy.probe_candidate_pool_limit)]
    soft = _sorted_by_probe_quality(
        [candidate for candidate in candidates if candidate.decision == "soft_rejected"]
    )[: min(policy.probe_rejected_pool_limit, max(0, policy.probe_candidate_pool_limit - len(hard)))]
    accepted_limit = max(0, policy.probe_candidate_pool_limit - len(soft) - len(hard))
    accepted = _sorted_by_probe_quality(
        [candidate for candidate in candidates if candidate.decision == "accepted"]
    )[:accepted_limit]
    return accepted + soft + hard


def _probe_weight(candidate: UrlCandidate, policy: UrlFilterPolicy, rng: random.Random | None) -> float:
    score = max(1.0, float(candidate.score.priority_score or candidate.suggested_priority or 1))
    exploration_multiplier = 1.0 + risk_aware_epsilon(candidate)
    structural_multiplier = 1.0 + THOMPSON.sample_bonus(candidate, rng=rng)
    if candidate.decision == "hard_rejected":
        return score * policy.hard_rejected_weight_multiplier * exploration_multiplier * structural_multiplier
    if candidate.decision == "soft_rejected":
        return score * policy.soft_rejected_weight_multiplier * exploration_multiplier * structural_multiplier
    return score * exploration_multiplier * structural_multiplier


def _sorted_by_probe_quality(candidates: list[UrlCandidate]) -> list[UrlCandidate]:
    return sorted(
        candidates,
        key=lambda candidate: (-(candidate.score.priority_score or candidate.suggested_priority), candidate.url),
    )


def _path_class(path: str) -> str:
    lowered = path.lower()
    if any(token in lowered for token in ("/article/", "/post/", "/thread/")):
        return "content"
    if any(token in lowered for token in ("/tag/", "/author/", "/archive/")):
        return "listing"
    return "other"
