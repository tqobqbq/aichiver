"""Typed payload projections for topic review workflows."""

from __future__ import annotations

from aichiver.db.models import GetUrl, GetUrlState
from aichiver.fixed_point import (
    normalize_one_hop_score,
    normalize_url_score,
    normalize_url_uncertainty,
)
from aichiver.learning.model.families import FamilyPrediction
from aichiver.learning.topic.features import PageFeatureExtraction

HIGH_TOPIC_THRESHOLD = 50
UNCERTAIN_TOPIC_THRESHOLD = 50


def is_reviewable_url(state: GetUrlState) -> bool:
    return not state.suppression_reason


def serialize_review_candidate(
    url: GetUrl,
    state: GetUrlState,
    *,
    original_url: str,
    observed_capture_id: int | None = None,
    page_features: PageFeatureExtraction | None = None,
    page_prediction: FamilyPrediction | None = None,
) -> dict[str, object]:
    topic_score = state.topic_score
    uncertainty_score = state.uncertainty
    evidence = _page_evidence(page_features)
    return {
        "url_id": url.id,
        "url": original_url,
        "observed_capture_id": (
            None if observed_capture_id is None else str(observed_capture_id)
        ),
        "topic_hit_score": topic_score,
        "topic_uncertainty_score": uncertainty_score,
        "priority_score": state.score,
        "review_reason": review_reason(topic_score=topic_score, uncertainty_score=uncertainty_score),
        "page_evidence": evidence,
        "evidence_complete": bool(
            page_features is not None
            and page_features.vector.has_sufficient_label_evidence
        ),
        "page_direct_model": _page_prediction(page_prediction),
        "current_projection": {
            "d": normalize_url_score(topic_score),
            "e1": normalize_one_hop_score(state.one_hop_score),
            "discovery": normalize_one_hop_score(state.discovery_score),
            "v": normalize_url_score(state.score),
            "uncertainty": normalize_url_uncertainty(uncertainty_score),
        },
    }


def review_reason(*, topic_score: int, uncertainty_score: int) -> str:
    if topic_score >= HIGH_TOPIC_THRESHOLD:
        return "high-topic"
    if uncertainty_score >= UNCERTAIN_TOPIC_THRESHOLD:
        return "uncertain-topic"
    return "frontier-candidate"


def _page_evidence(features: PageFeatureExtraction | None) -> dict[str, object] | None:
    if features is None:
        return None
    vector = features.vector
    dom = features.dom
    return {
        "feature_schema_version": vector.schema_version,
        "readable_text": features.readable_text[:12_000],
        "readable_text_truncated_for_review": len(features.readable_text) > 12_000,
        "readable_char_count": vector.readable_char_count,
        "token_count": vector.token_count,
        "feature_count": len(vector.indices),
        "feature_vector_truncated": vector.truncated,
        "keyword_matches": [
            {
                "term": item.term,
                "kind": item.kind,
                "occurrences": item.occurrences,
            }
            for item in features.keyword_matches
        ],
        "dom": {
            "is_probably_readable": dom.is_probably_readable,
            "paragraph_count": dom.paragraph_count,
            "content_block_count": dom.content_block_count,
            "candidate_content_block_count": dom.candidate_content_block_count,
            "template_noise_ratio": dom.template_noise_ratio,
            "region_counts": dict(dom.region_counts),
            "language": dom.language,
        },
    }


def _page_prediction(
    prediction: FamilyPrediction | None,
) -> dict[str, object] | None:
    if prediction is None:
        return None
    return {
        "mean": prediction.mean_expected_value,
        "trust": prediction.trust,
        "disagreement": prediction.member_disagreement,
        "evidence_count": prediction.evidence_count,
        "lineage": prediction.lineage,
        "served_update_counter": prediction.served_update_counter,
    }
