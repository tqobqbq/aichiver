from __future__ import annotations

from webarchiver.db.enums import LinkDecision
from webarchiver.scoring.link_features import LinkFeatures


def decide_link(score: int) -> LinkDecision:
    if score >= 50:
        return LinkDecision.CRAWL
    if score >= 10:
        return LinkDecision.DEFER
    return LinkDecision.SKIP


def score_link(features: LinkFeatures) -> tuple[int, LinkDecision, dict[str, int]]:
    score = 0
    breakdown = {"same_domain": 0, "likely_content_path": 0, "trap_penalty": 0}
    if features.same_domain:
        score += 30
        breakdown["same_domain"] = 30
    if features.likely_content_path:
        score += 50
        breakdown["likely_content_path"] = 50
    if features.looks_like_trap:
        score -= 80
        breakdown["trap_penalty"] = -80

    return score, decide_link(score), breakdown
